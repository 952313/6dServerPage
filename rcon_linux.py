import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import os
import re
import select
import signal
import sqlite3
import struct
import threading
import time
from dotenv import load_dotenv
from mcrcon import MCRcon

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ==================== 加载 .env 配置 ====================
_env_path = os.path.join(BASE_DIR, ".env")
if os.path.isfile(_env_path):
  load_dotenv(dotenv_path=_env_path, override=False)
else:
  load_dotenv(override=False)

# ==================== 路径配置 ====================
SERVER_DIR = os.getenv("MC_SERVER_DIR", BASE_DIR)
LOG_PATH = os.getenv(
    "MC_LOG_PATH", os.path.join(SERVER_DIR, "logs", "latest.log")
)
DB_PATH = os.getenv("DB_PATH", os.path.join(SERVER_DIR, "server_portal.db"))

# ==================== 数据库表与字段配置（按实际库结构调整） ====================
REGISTRATIONS_TABLE = os.getenv("REGISTRATIONS_TABLE", "registrations")
REG_USERNAME_COL = os.getenv("REG_USERNAME_COL", "mc_username")

BANS_TABLE = os.getenv("BANS_TABLE", "bans")
BAN_USERNAME_COL = os.getenv("BAN_USERNAME_COL", "mc_username")
BAN_REASON_COL = os.getenv("BAN_REASON_COL", "reason")
BAN_ACTIVE_COL = os.getenv("BAN_ACTIVE_COL", "is_banned")
BAN_UNTIL_COL = os.getenv("BAN_UNTIL_COL", "banned_until")

# ==================== RCON 与业务配置 ====================
RCON_HOST = os.getenv("RCON_HOST", "127.0.0.1")
RCON_PORT = int(os.getenv("RCON_PORT", "25575"))
RCON_PASSWORD = os.getenv("RCON_PASSWORD", "")

# 服务端会把 JSON 原样当文本显示，默认使用纯文本
KICK_MESSAGE = os.getenv("KICK_MESSAGE", "请在官网上注册")
BAN_KICK_MESSAGE = os.getenv("BAN_KICK_MESSAGE", "你已被封禁")

LIST_INTERVAL_SECONDS = float(os.getenv("LIST_INTERVAL_SECONDS", "30.0"))
KICK_COOLDOWN_SECONDS = float(os.getenv("KICK_COOLDOWN_SECONDS", "5.0"))
MISSING_LOG_TIP_INTERVAL = float(
    os.getenv("MISSING_LOG_TIP_INTERVAL", "15.0")
)
DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"
ENABLE_KICK_ON_JOIN = os.getenv("ENABLE_KICK_ON_JOIN", "true").lower() == "true"

EXEMPT_PLAYERS = {
    name.strip().lower()
    for name in os.getenv("EXEMPT_PLAYERS", "").split(",")
    if name.strip()
}

JOIN_PATTERN = re.compile(
    r"\[[^\]]+/INFO\]:\s+([A-Za-z0-9_]{1,16})\s+(?:joined the game|加入了游戏|进入了游戏)\s*$"
)
MC_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# ==================== Linux inotify 常量与 libc 绑定 ====================
IN_NONBLOCK = 0x00000800
IN_CLOEXEC = 0x00080000

IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_IGNORED = 0x00008000

_INOTIFY_EVENT_STRUCT = struct.Struct("iIII")
_INOTIFY_EVENT_SIZE = _INOTIFY_EVENT_STRUCT.size


@dataclass(frozen=True)
class PlayerAccessDecision:
  allowed: bool
  kick_category: str = ""  # "BANNED" | "UNREGISTERED"
  reason: str = ""


def _load_libc() -> ctypes.CDLL:
  libc = ctypes.CDLL("libc.so.6", use_errno=True)
  libc.inotify_init1.argtypes = [ctypes.c_int]
  libc.inotify_init1.restype = ctypes.c_int
  libc.inotify_add_watch.argtypes = [
      ctypes.c_int,
      ctypes.c_char_p,
      ctypes.c_uint32,
  ]
  libc.inotify_add_watch.restype = ctypes.c_int
  libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
  libc.inotify_rm_watch.restype = ctypes.c_int
  return libc


_LIBC = _load_libc()


def now_str() -> str:
  return datetime.now().strftime("%H:%M:%S")


def log_line(msg: str) -> None:
  print(msg, flush=True)


def sanitize_rcon_reason(reason: str) -> str:
  """清理换行符，避免把一条 RCON 指令拆成多条。"""
  return re.sub(r"[\r\n]+", " ", reason or "").strip()


def _safe_ident(name: str, env_key: str) -> str:
  val = (name or "").strip()
  if not _IDENT_RE.match(val):
    raise ValueError(f"非法 SQL 标识符 {env_key}={name!r}")
  return val


def _parse_ban_until_ts(raw_val) -> float | None:
  """解析封禁到期时间；返回 None 表示无到期时间或无法解析。"""
  if raw_val is None or raw_val == "":
    return None
  if isinstance(raw_val, (int, float)):
    return float(raw_val)
  s = str(raw_val).strip()
  if not s:
    return None
  try:
    return float(s)
  except ValueError:
    pass
  try:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
      dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()
  except ValueError:
    return None


def _is_ban_record_active(row_dict: dict, now_ts: float) -> tuple[bool, str]:
  """判断单条封禁记录当前是否生效，并返回踢出理由。"""
  db_reason = ""
  if BAN_REASON_COL:
    raw_reason = row_dict.get(BAN_REASON_COL)
    if raw_reason is not None and str(raw_reason).strip():
      db_reason = str(raw_reason).strip()

  if BAN_ACTIVE_COL and BAN_ACTIVE_COL in row_dict:
    active_val = row_dict.get(BAN_ACTIVE_COL)
    if isinstance(active_val, bool):
      if not active_val:
        return False, ""
    elif isinstance(active_val, (int, float)):
      if int(active_val) == 0:
        return False, ""
    elif active_val is not None:
      norm = str(active_val).strip().lower()
      if norm in ("0", "false", "no", "off", "unbanned", "inactive", "expired"):
        return False, ""

  if BAN_UNTIL_COL and BAN_UNTIL_COL in row_dict:
    until_ts = _parse_ban_until_ts(row_dict.get(BAN_UNTIL_COL))
    if until_ts is not None and until_ts <= now_ts:
      return False, ""

  reason = db_reason or BAN_KICK_MESSAGE or "你已被封禁"
  return True, reason


def print_missing_log_tips(log_path: str, exc: OSError) -> None:
  """找不到或无法访问日志文件时输出针对性排查提示。"""
  parent_dir = os.path.dirname(log_path)
  parent_exists = os.path.isdir(parent_dir)
  log_line(f"[{now_str()}] [WARN] 无法访问日志文件: {log_path}")
  log_line(f"       原因: {type(exc).__name__}: {exc}")
  log_line(
      f"       父目录存在: {parent_exists} ({parent_dir}) | 服务器目录:"
      f" {os.path.abspath(SERVER_DIR)}"
  )
  log_line(
      "       Tips: 1) 核对 .env 中 MC_SERVER_DIR / MC_LOG_PATH"
      " 路径拼写与大小写；"
  )
  log_line("             2) 确认 MC 服务端已启动并生成 logs/latest.log；")
  log_line(
      "             3) 确认 systemd 运行用户对该路径及父目录有读取/遍历权限。"
  )


class StopController:
  """线程安全的退出信号控制与唤醒管道。"""

  def __init__(self) -> None:
    self._event = threading.Event()
    self._r_fd, self._w_fd = os.pipe()
    os.set_blocking(self._r_fd, False)
    os.set_blocking(self._w_fd, False)

  @property
  def read_fd(self) -> int:
    return self._r_fd

  def is_set(self) -> bool:
    return self._event.is_set()

  def trigger(self) -> None:
    if not self._event.is_set():
      self._event.set()
      try:
        os.write(self._w_fd, b"\x01")
      except OSError:
        pass

  def drain_pipe(self) -> None:
    while True:
      try:
        data = os.read(self._r_fd, 64)
        if not data:
          break
      except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
          break
        raise

  def close(self) -> None:
    for fd in (self._r_fd, self._w_fd):
      if fd is not None:
        try:
          os.close(fd)
        except OSError:
          pass
    self._r_fd = -1
    self._w_fd = -1


class PersistentRconClient:
  """保持 RCON 长连接；仅在尚未连接或发送失败断开时才新建连接。"""

  def __init__(
      self, host: str, port: int, password: str, timeout: int = 5
  ) -> None:
    self.host = host
    self.port = port
    self.password = password
    self.timeout = timeout
    self._conn: MCRcon | None = None
    self._lock = threading.Lock()

  def _close_locked(self) -> None:
    if self._conn is not None:
      try:
        self._conn.disconnect()
      except Exception:
        pass
      self._conn = None

  def _ensure_connected_locked(self) -> MCRcon:
    """没有可用连接时才创建并登录新连接。"""
    if not self.password:
      raise RuntimeError("未设置 RCON_PASSWORD，无法连接 RCON。")

    if self._conn is not None:
      return self._conn

    client = MCRcon(
        self.host, self.password, port=self.port, timeout=self.timeout
    )
    client.connect()
    self._conn = client
    log_line(f"[{now_str()}] [RCON] 已建立长连接 -> {self.host}:{self.port}")
    return self._conn

  def send_command(self, command: str) -> str:
    """复用现有连接发送指令；若连接已失效则自动重连一次再试。"""
    with self._lock:
      last_exc: Exception | None = None
      for attempt in (1, 2):
        try:
          conn = self._ensure_connected_locked()
          return conn.command(command)
        except Exception as exc:
          last_exc = exc
          log_line(
              f"[{now_str()}] [RCON WARN] 指令 '{command}' 发送异常（第"
              f" {attempt} 次），重置连接: {exc}"
          )
          self._close_locked()
      assert last_exc is not None
      raise last_exc

  def close(self) -> None:
    with self._lock:
      if self._conn is not None:
        self._close_locked()
        log_line(f"[{now_str()}] [RCON] 长连接已关闭。")


def evaluate_player_access(
    db_path: str, raw_player_name: str
) -> PlayerAccessDecision:
  """综合判断玩家是否已封禁或已登记；封禁优先拦截。"""
  target = raw_player_name.strip().lower()
  if not target:
    return PlayerAccessDecision(
        allowed=False,
        kick_category="UNREGISTERED",
        reason=KICK_MESSAGE,
    )
  if target in EXEMPT_PLAYERS:
    return PlayerAccessDecision(allowed=True)

  if not os.path.isfile(db_path):
    raise FileNotFoundError(f"找不到数据库文件: {db_path}")

  reg_table = _safe_ident(REGISTRATIONS_TABLE, "REGISTRATIONS_TABLE")
  reg_user_col = _safe_ident(REG_USERNAME_COL, "REG_USERNAME_COL")
  ban_table = _safe_ident(BANS_TABLE, "BANS_TABLE")
  ban_user_col = _safe_ident(BAN_USERNAME_COL, "BAN_USERNAME_COL")

  norm_db = os.path.abspath(db_path)
  uri = f"file:{norm_db}?mode=ro"
  conn = sqlite3.connect(uri, uri=True, timeout=5.0)
  conn.row_factory = sqlite3.Row
  try:
    conn.execute("PRAGMA busy_timeout = 3000;")
    now_ts = time.time()

    # 1. 先检查是否处于封禁状态
    try:
      ban_cur = conn.execute(
          f"""
                SELECT *
                FROM {ban_table}
                WHERE LOWER(TRIM({ban_user_col})) = ?
                """,
          (target,),
      )
      for row in ban_cur.fetchall():
        active, ban_reason = _is_ban_record_active(dict(row), now_ts)
        if active:
          return PlayerAccessDecision(
              allowed=False,
              kick_category="BANNED",
              reason=ban_reason,
          )
    except sqlite3.OperationalError as exc:
      if "no such table" in str(exc).lower():
        log_line(
            f"[{now_str()}] [WARN] 封禁表 '{ban_table}' 不存在，跳过封禁查库。"
        )
      else:
        raise

    # 2. 再检查是否已完成官网登记
    reg_cur = conn.execute(
        f"""
            SELECT 1
            FROM {reg_table}
            WHERE LOWER(TRIM({reg_user_col})) = ?
            LIMIT 1
            """,
        (target,),
    )
    if reg_cur.fetchone() is not None:
      return PlayerAccessDecision(allowed=True)

    return PlayerAccessDecision(
        allowed=False,
        kick_category="UNREGISTERED",
        reason=KICK_MESSAGE,
    )
  finally:
    conn.close()


def is_player_registered(db_path: str, raw_player_name: str) -> bool:
  """兼容旧接口：返回玩家是否允许进服（未封禁且已登记/豁免）。"""
  return evaluate_player_access(db_path, raw_player_name).allowed


def parse_online_players_from_list_output(output: str) -> list[str]:
  """从 list 指令输出中提取在线玩家名列表。"""
  clean = re.sub(r"§.", "", output or "").strip()
  if ":" not in clean:
    return []

  after_colon = clean.split(":", 1)[1].strip()
  if not after_colon:
    return []

  players: list[str] = []
  for part in after_colon.split(","):
    name = part.strip()
    if MC_USERNAME_RE.match(name):
      players.append(name)
  return players


class InotifyLogWatcher:
  """基于 Linux inotify 事件触发的增量日志监听，支持文件轮替/重建/截断。"""

  def __init__(self, log_path: str) -> None:
    self.log_path = os.path.abspath(log_path)
    self.parent_dir = os.path.dirname(self.log_path)
    self.target_basename = os.path.basename(self.log_path)

    self.inotify_fd = _LIBC.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
    if self.inotify_fd < 0:
      err = ctypes.get_errno()
      raise OSError(err, os.strerror(err))

    self._dir_wd: int | None = None
    self._file_wd: int | None = None
    self._file_obj = None
    self._inode: int | None = None
    self._offset: int = 0
    self._initialized = False

    self._sync_watches(initial=True)

  @property
  def fd(self) -> int:
    return self.inotify_fd

  def _add_watch(self, path: str, mask: int) -> int | None:
    wd = _LIBC.inotify_add_watch(self.inotify_fd, path.encode("utf-8"), mask)
    if wd < 0:
      return None
    return wd

  def _rm_watch(self, wd: int | None) -> None:
    if wd is not None and wd >= 0:
      try:
        _LIBC.inotify_rm_watch(self.inotify_fd, wd)
      except OSError:
        pass

  def _close_file_handle(self) -> None:
    if self._file_obj is not None:
      try:
        self._file_obj.close()
      except OSError:
        pass
      self._file_obj = None
    self._inode = None
    self._offset = 0

  def _read_from_offset(self) -> list[str]:
    if self._file_obj is None:
      return []
    lines: list[str] = []
    self._file_obj.seek(self._offset)
    while True:
      line = self._file_obj.readline()
      if not line:
        break
      self._offset = self._file_obj.tell()
      lines.append(line)
    return lines

  def _open_log_file(self, at_end: bool) -> list[str]:
    try:
      if not os.path.isfile(self.log_path):
        return []
      st = os.stat(self.log_path)
      cur_ino = getattr(st, "st_ino", None)

      if (
          self._file_obj is not None
          and self._inode is not None
          and cur_ino == self._inode
      ):
        if st.st_size < self._offset:
          self._offset = 0
          self._file_obj.seek(0, os.SEEK_SET)
        return self._read_from_offset()

      tail: list[str] = []
      if self._file_obj is not None:
        tail = self._read_from_offset()
        self._close_file_handle()

      f = open(self.log_path, "r", encoding="utf-8", errors="replace")
      if at_end:
        f.seek(0, os.SEEK_END)
        self._offset = f.tell()
      else:
        f.seek(0, os.SEEK_SET)
        self._offset = 0
      self._file_obj = f
      self._inode = cur_ino
      self._initialized = True

      if not at_end:
        tail.extend(self._read_from_offset())
      return tail
    except OSError:
      return []

  def _sync_watches(self, initial: bool = False) -> list[str]:
    """确保父目录与目标日志文件均挂上 inotify watch，并同步文件句柄。"""
    collected: list[str] = []

    if os.path.isdir(self.parent_dir) and self._dir_wd is None:
      self._dir_wd = self._add_watch(
          self.parent_dir,
          IN_CREATE | IN_MOVED_TO | IN_MOVED_FROM | IN_DELETE,
      )

    if os.path.isfile(self.log_path):
      if self._file_wd is None:
        self._file_wd = self._add_watch(
            self.log_path,
            IN_MODIFY | IN_ATTRIB | IN_MOVE_SELF | IN_DELETE_SELF,
        )
      collected.extend(self._open_log_file(at_end=not self._initialized))
    elif not initial and self._file_obj is not None:
      collected.extend(self._read_from_offset())
      self._close_file_handle()
      self._rm_watch(self._file_wd)
      self._file_wd = None

    return collected

  def _drain_inotify_events(self) -> tuple[bool, bool]:
    """读取所有待处理 inotify 事件；返回 (是否需读文件, 是否需重建 watch)。"""
    need_read = False
    need_rearm = False
    buf = bytearray()

    while True:
      try:
        chunk = os.read(self.inotify_fd, 65536)
        if not chunk:
          break
        buf.extend(chunk)
      except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
          break
        raise

    pos = 0
    total = len(buf)
    while pos + _INOTIFY_EVENT_SIZE <= total:
      wd, mask, _cookie, name_len = _INOTIFY_EVENT_STRUCT.unpack_from(buf, pos)
      pos += _INOTIFY_EVENT_SIZE
      raw_name = bytes(buf[pos : pos + name_len])
      pos += name_len
      event_name = raw_name.rstrip(b"\x00").decode("utf-8", errors="replace")

      if mask & IN_IGNORED:
        if wd == self._file_wd:
          self._file_wd = None
        elif wd == self._dir_wd:
          self._dir_wd = None
        need_rearm = True
        continue

      if wd == self._file_wd:
        if mask & (IN_MODIFY | IN_ATTRIB):
          need_read = True
        if mask & (IN_MOVE_SELF | IN_DELETE_SELF):
          need_read = True
          need_rearm = True
          self._rm_watch(self._file_wd)
          self._file_wd = None

      elif wd == self._dir_wd:
        if event_name == self.target_basename and (
            mask & (IN_CREATE | IN_MOVED_TO | IN_DELETE | IN_MOVED_FROM)
        ):
          need_read = True
          need_rearm = True

    return need_read, need_rearm

  def handle_event(self) -> list[str]:
    """响应 inotify 唤醒后读取新增行。"""
    need_read, need_rearm = self._drain_inotify_events()
    lines: list[str] = []

    if need_rearm or self._dir_wd is None or self._file_wd is None:
      lines.extend(self._sync_watches(initial=False))

    if need_read:
      lines.extend(self._open_log_file(at_end=False))

    return lines

  def check_log_accessible(self) -> None:
    """触发一次 stat 校验；若文件不可访问则抛出 OSError。"""
    os.stat(self.log_path)
    if self._dir_wd is None or self._file_wd is None:
      self._sync_watches(initial=False)

  def close(self) -> None:
    self._close_file_handle()
    self._rm_watch(self._file_wd)
    self._rm_watch(self._dir_wd)
    self._file_wd = None
    self._dir_wd = None
    if self.inotify_fd is not None and self.inotify_fd >= 0:
      try:
        os.close(self.inotify_fd)
      except OSError:
        pass
      self.inotify_fd = -1


class EnforcementController:
  """统一管理封禁/登记校验、冷却、长连 RCON 与踢出动作。"""

  def __init__(self, db_path: str, rcon_client: PersistentRconClient) -> None:
    self.db_path = os.path.abspath(db_path)
    self.rcon = rcon_client
    self._last_kick_at: dict[tuple[str, str], float] = {}

  def _in_cooldown(
      self, lower_name: str, kick_category: str, now: float
  ) -> bool:
    last_ts = self._last_kick_at.get((lower_name, kick_category))
    if last_ts is not None and (now - last_ts) < KICK_COOLDOWN_SECONDS:
      return True
    return False

  def kick_player(
      self, raw_player_name: str, reason: str = KICK_MESSAGE
  ) -> None:
    safe_reason = sanitize_rcon_reason(reason)
    command = (
        f"kick {raw_player_name} {safe_reason}".strip()
        if safe_reason
        else f"kick {raw_player_name}"
    )
    if DRY_RUN:
      log_line(f"[{now_str()}] [DRY-RUN KICK] 模拟执行 -> {command}")
      return

    resp = self.rcon.send_command(command)
    log_line(
        f"[{now_str()}] [RCON KICK] 玩家='{raw_player_name}' | 回显='{resp}'"
    )

  def check_and_kick(self, raw_name: str, source: str) -> None:
    lower_name = raw_name.strip().lower()
    if not lower_name:
      return

    try:
      decision = evaluate_player_access(self.db_path, raw_name)
    except Exception as exc:
      log_line(f"[{now_str()}] [WARN] [{source}] 查库失败（{raw_name}）: {exc}")
      return

    if decision.allowed:
      log_line(
          f"[{now_str()}] [{source}] 玩家 {raw_name} 已登记且未封禁或已豁免，放行。"
      )
      return

    now = time.monotonic()
    if self._in_cooldown(lower_name, decision.kick_category, now):
      return

    try:
      self.kick_player(raw_name, decision.reason)
      self._last_kick_at[(lower_name, decision.kick_category)] = now
    except Exception as exc:
      log_line(
          f"[{now_str()}] [ERROR] [{source}]"
          f" 踢出({decision.kick_category}) {raw_name} 失败: {exc}"
      )

  def audit_online_players(self) -> None:
    """复用长连执行 RCON list，检查当前在线玩家。"""
    if DRY_RUN and not RCON_PASSWORD:
      return

    try:
      resp = self.rcon.send_command("list")
    except Exception as exc:
      log_line(f"[{now_str()}] [WARN] 执行 RCON list 失败: {exc}")
      return

    online_players = parse_online_players_from_list_output(resp)
    log_line(
        f"[{now_str()}] [LIST AUDIT] 在线玩家 ({len(online_players)}):"
        f" {online_players}"
    )
    for player_name in online_players:
      self.check_and_kick(player_name, source="LIST")


def _process_lines(lines: list[str], controller: EnforcementController) -> None:
  for line in lines:
    cleaned = line.strip()
    if not cleaned:
      continue
    match = JOIN_PATTERN.search(cleaned)
    if match:
      raw_name = match.group(1)
      log_line(f"[{now_str()}] [JOIN] 检测到玩家进服: {raw_name}")
      if ENABLE_KICK_ON_JOIN:
        controller.check_and_kick(raw_name, source="LOG")


def run_forever() -> None:
  stop_ctrl = StopController()

  def _on_signal(signum: int, _frame) -> None:
    log_line(f"\n[{now_str()}] [STOP] 收到信号 {signum}，准备优雅退出...")
    stop_ctrl.trigger()

  signal.signal(signal.SIGINT, _on_signal)
  signal.signal(signal.SIGTERM, _on_signal)

  log_line(f"[START] MODE       = Linux inotify event-driven")
  log_line(f"[START] SERVER_DIR = {os.path.abspath(SERVER_DIR)}")
  log_line(f"[START] LOG_PATH   = {os.path.abspath(LOG_PATH)}")
  log_line(f"[START] DB_PATH    = {os.path.abspath(DB_PATH)}")
  log_line(f"[START] TABLES     = reg:{REGISTRATIONS_TABLE}, ban:{BANS_TABLE}")
  log_line(
      f"[START] RCON       = {RCON_HOST}:{RCON_PORT}"
      f" (DRY_RUN={DRY_RUN}, KICK_ON_JOIN={ENABLE_KICK_ON_JOIN},"
      f" LIST_INTERVAL={LIST_INTERVAL_SECONDS}s)"
  )

  watcher = InotifyLogWatcher(LOG_PATH)
  rcon_client = PersistentRconClient(
      RCON_HOST, RCON_PORT, RCON_PASSWORD, timeout=5
  )
  controller = EnforcementController(DB_PATH, rcon_client)
  last_list_check = time.monotonic()
  last_missing_tip = 0.0

  poller = select.poll()
  poller.register(watcher.fd, select.POLLIN)
  poller.register(stop_ctrl.read_fd, select.POLLIN)

  try:
    try:
      watcher.check_log_accessible()
    except OSError as exc:
      last_missing_tip = time.monotonic()
      print_missing_log_tips(watcher.log_path, exc)

    while not stop_ctrl.is_set():
      now = time.monotonic()
      next_audit_in = max(0.0, LIST_INTERVAL_SECONDS - (now - last_list_check))
      timeout_ms = int(next_audit_in * 1000)

      events = poller.poll(timeout_ms)
      if stop_ctrl.is_set():
        break

      for fd, event in events:
        if fd == stop_ctrl.read_fd:
          stop_ctrl.drain_pipe()
          break
        if fd == watcher.fd and (event & select.POLLIN):
          new_lines = watcher.handle_event()
          _process_lines(new_lines, controller)

      now = time.monotonic()
      try:
        watcher.check_log_accessible()
      except OSError as exc:
        if now - last_missing_tip >= MISSING_LOG_TIP_INTERVAL:
          last_missing_tip = now
          print_missing_log_tips(watcher.log_path, exc)

      if now - last_list_check >= LIST_INTERVAL_SECONDS:
        last_list_check = now
        controller.audit_online_players()

  finally:
    poller.unregister(watcher.fd)
    poller.unregister(stop_ctrl.read_fd)
    watcher.close()
    rcon_client.close()
    stop_ctrl.close()
    log_line(f"[{now_str()}] [STOP] 已退出监听。")


if __name__ == "__main__":
  run_forever()