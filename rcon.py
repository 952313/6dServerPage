from dataclasses import dataclass
from datetime import datetime, timezone
import os
import re
import sqlite3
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

POLL_INTERVAL = float(os.getenv("POLL_INTERVAL", "0.5"))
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


@dataclass(frozen=True)
class PlayerAccessDecision:
  allowed: bool
  kick_category: str = ""  # "BANNED" | "UNREGISTERED"
  reason: str = ""


def now_str() -> str:
  return datetime.now().strftime("%H:%M:%S")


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
  print(f"[{now_str()}] [WARN] 无法访问日志文件: {log_path}")
  print(f"       原因: {type(exc).__name__}: {exc}")
  print(
      f"       父目录存在: {parent_exists} ({parent_dir}) | 建议服务器目录:"
      f" {os.path.abspath(SERVER_DIR)}"
  )
  print(
      "       Tips: 1) 核对 .env 中 MC_SERVER_DIR / MC_LOG_PATH"
      " 路径与盘符拼写是否正确；"
  )
  print(
      "             2) 确认 MC 服务端已启动并生成 logs\\latest.log；"
  )
  print(
      "             3) 确认当前运行脚本的用户对该路径有读取权限。"
  )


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
    print(f"[{now_str()}] [RCON] 已建立长连接 -> {self.host}:{self.port}")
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
          print(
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
        print(f"[{now_str()}] [RCON] 长连接已关闭。")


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

  norm_db = os.path.abspath(db_path).replace("\\", "/")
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
        print(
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


class WindowsRotatingLogWatcher:
  """Windows 兼容：字节偏移增量读取 + 日志清空/重命名重建自动切换。"""

  def __init__(self, log_path: str) -> None:
    self.log_path = os.path.abspath(log_path)
    self.file_obj = None
    self.inode: int | None = None
    self.offset: int = 0
    self._initialized = False

  def _close(self) -> None:
    if self.file_obj is not None:
      try:
        self.file_obj.close()
      except OSError:
        pass
      self.file_obj = None
    self.inode = None
    self.offset = 0

  def _read_from_offset(self) -> list[str]:
    if self.file_obj is None:
      return []
    lines: list[str] = []
    self.file_obj.seek(self.offset)
    while True:
      line = self.file_obj.readline()
      if not line:
        break
      self.offset = self.file_obj.tell()
      lines.append(line)
    return lines

  def _open_file(self, at_end: bool) -> bool:
    try:
      if not os.path.isfile(self.log_path):
        return False
      st = os.stat(self.log_path)
      f = open(self.log_path, "r", encoding="utf-8", errors="replace")
      if at_end:
        f.seek(0, os.SEEK_END)
        self.offset = f.tell()
      else:
        f.seek(0, os.SEEK_SET)
        self.offset = 0
      self.file_obj = f
      self.inode = getattr(st, "st_ino", None)
      self._initialized = True
      return True
    except OSError:
      self._close()
      return False

  def read_new_lines(self) -> list[str]:
    """安全读取新增行；处理文件消失、截断清空以及替换/重建。"""
    if not os.path.exists(self.log_path):
      tail = self._read_from_offset()
      self._close()
      return tail

    try:
      st = os.stat(self.log_path)
    except OSError:
      return []

    cur_ino = getattr(st, "st_ino", None)

    if self.file_obj is None:
      use_end = not self._initialized
      if not self._open_file(at_end=use_end):
        return []

    if self.inode is not None and cur_ino is not None and cur_ino != self.inode:
      tail = self._read_from_offset()
      self._close()
      if self._open_file(at_end=False):
        tail.extend(self._read_from_offset())
      return tail

    if st.st_size < self.offset:
      self.offset = 0
      self.file_obj.seek(0, os.SEEK_SET)

    return self._read_from_offset()

  def close(self) -> None:
    self._close()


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
      print(f"[{now_str()}] [DRY-RUN KICK] 模拟执行 -> {command}")
      return

    resp = self.rcon.send_command(command)
    print(
        f"[{now_str()}] [RCON KICK] 玩家='{raw_player_name}' | 回显='{resp}'"
    )

  def check_and_kick(self, raw_name: str, source: str) -> None:
    lower_name = raw_name.strip().lower()
    if not lower_name:
      return

    try:
      decision = evaluate_player_access(self.db_path, raw_name)
    except Exception as exc:
      print(f"[{now_str()}] [WARN] [{source}] 查库失败（{raw_name}）: {exc}")
      return

    if decision.allowed:
      print(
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
      print(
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
      print(f"[{now_str()}] [WARN] 执行 RCON list 失败: {exc}")
      return

    online_players = parse_online_players_from_list_output(resp)
    print(
        f"[{now_str()}] [LIST AUDIT] 在线玩家 ({len(online_players)}):"
        f" {online_players}"
    )
    for player_name in online_players:
      self.check_and_kick(player_name, source="LIST")


def run_forever() -> None:
  print(f"[START] SERVER_DIR = {os.path.abspath(SERVER_DIR)}")
  print(f"[START] LOG_PATH   = {os.path.abspath(LOG_PATH)}")
  print(f"[START] DB_PATH    = {os.path.abspath(DB_PATH)}")
  print(f"[START] TABLES     = reg:{REGISTRATIONS_TABLE}, ban:{BANS_TABLE}")
  print(
      f"[START] RCON       = {RCON_HOST}:{RCON_PORT}"
      f" (DRY_RUN={DRY_RUN}, KICK_ON_JOIN={ENABLE_KICK_ON_JOIN},"
      f" LIST_INTERVAL={LIST_INTERVAL_SECONDS}s)"
  )

  watcher = WindowsRotatingLogWatcher(LOG_PATH)
  rcon_client = PersistentRconClient(
      RCON_HOST, RCON_PORT, RCON_PASSWORD, timeout=5
  )
  controller = EnforcementController(DB_PATH, rcon_client)
  last_list_check = time.monotonic()
  last_missing_tip = 0.0

  try:
    while True:
      new_lines = watcher.read_new_lines()
      for line in new_lines:
        cleaned = line.strip()
        if not cleaned:
          continue
        match = JOIN_PATTERN.search(cleaned)
        if match:
          raw_name = match.group(1)
          print(f"[{now_str()}] [JOIN] 检测到玩家进服: {raw_name}")
          if ENABLE_KICK_ON_JOIN:
            controller.check_and_kick(raw_name, source="LOG")

      now = time.monotonic()
      try:
        os.path.getsize(watcher.log_path)
      except OSError as exc:
        if now - last_missing_tip >= MISSING_LOG_TIP_INTERVAL:
          last_missing_tip = now
          print_missing_log_tips(watcher.log_path, exc)

      if now - last_list_check >= LIST_INTERVAL_SECONDS:
        last_list_check = now
        controller.audit_online_players()

      time.sleep(POLL_INTERVAL)
  except KeyboardInterrupt:
    print(f"\n[{now_str()}] [STOP] 已停止监听。")
  finally:
    watcher.close()
    rcon_client.close()


if __name__ == "__main__":
  run_forever()