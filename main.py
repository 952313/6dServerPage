from contextlib import asynccontextmanager
import os
import secrets
import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional, Literal

import aiosqlite
import uvicorn
from aiosmtplib import SMTP
from email.message import EmailMessage
from fastapi import FastAPI, Request, Response, HTTPException, Depends, status
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired


def load_dotenv(dotenv_path: str = ".env") -> None:
    if not os.path.isfile(dotenv_path):
        return
    with open(dotenv_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
                val = val[1:-1]
            os.environ.setdefault(key, val)


load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ==================== 配置区 ====================
APP_NAME = "6D Server (6dSever)"
SERVER_ADDR = "MC.JasonYang.xyz"
MC_VERSION = "1.20.1"
LOADER = "Fabric"
ONLINE_MODE = False

# 邮件发送冷却时间（秒），刷新页面后仍生效
EMAIL_COOLDOWN_SECONDS = 60

# GitHub Page 链接
GITHUB_PAGES_URL = "https://github.com/952313/6dServerPage"

# 主图目录（相对项目根目录或绝对路径）
PICS_DIR = os.getenv("PICS_DIR", os.path.join(BASE_DIR, "pics"))
# 模组存放目录
MODS_DIR = os.getenv("MODS_DIR", os.path.join(BASE_DIR, "mods"))

SECRET_KEY = os.getenv("APP_SECRET_KEY", secrets.token_hex(32))
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "server_portal.db"))

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.resend.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", "HomeAssistant@JasonYang.xyz")
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").lower() == "true"

# 会话 Cookie 安全配置（HTTPS 环境下可设置 COOKIE_SECURE=true）
COOKIE_NAME = "sixd_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"

serializer = URLSafeTimedSerializer(SECRET_KEY, salt="sixd-session-v1")

ADMINS_INTRO = [
    {
        "name": "6D",
        "bio": """游戏名：SHAUA/omega_599
服务器创始人管理员之一
主要在早期建造建筑以及近期建造房产，装饰性建筑，以及想法思路开发""",
    },
    {
        "name": "杨锦程",
        "bio": """游戏名：Yang/Jason952313
服务器管理员之一
主要负责服务器的维护和管理，以及玩家问题的解决。
提供服务器运行环境和网页托管（就是你现在看的这个）。""",
    },
]

# 清理 .disabled 后的可用 Mods 列表（实际磁盘文件名可带 (1)）
MODS_DATA = {
    "required": [
        {
            "file": "aviator-dreams-reloaded-fabric-1.2.8+1.20.1.jar",
            "name": "Aviator Dreams Reloaded",
            "desc": "航空与飞行主题模组，扩展飞行器与空域体验。"
        },
        {
            "file": "cc-tweaked-1.20.1-fabric-1.117.1.jar",
            "name": "CC: Tweaked",
            "desc": "可编程电脑与 Turtle 自动化控制，支持 Lua 脚本编写。"
        },
        {
            "file": "classicpipes-fabric-1.20.1-1.1.7.jar",
            "name": "Classic Pipes",
            "desc": "经典管道系统，实现物品与流体传输自动化。"
        },
        {
            "file": "cloth-config-11.1.136-fabric.jar",
            "name": "Cloth Config API",
            "desc": "多个 Fabric 模组依赖的配置界面库。"
        },
        {
            "file": "fabric-api-0.92.12+1.20.1.jar",
            "name": "Fabric API",
            "desc": "Fabric 核心钩子与通用接口库（必需前置）。"
        },
        {
            "file": "fabric-language-kotlin-1.14.2+kotlin.2.4.21.jar",
            "name": "Fabric Language Kotlin",
            "desc": "为使用 Kotlin 编写的 Fabric 模组提供语言运行库。"
        },
        {
            "file": "fabric-token-login-1.1.2.jar",
            "name": "Fabric Token Login",
            "desc": "令牌登录辅助模组。"
        },
        {
            "file": "immersive_aircraft-1.5.0+1.20.1-fabric.jar",
            "name": "Immersive Aircraft",
            "desc": "沉浸式载具与飞机模组，适合地图与航线探索。"
        },
        {
            "file": "mpsync-1.20.1-fabric-1.4.2.jar",
            "name": "MP Sync",
            "desc": "多人联机数据同步模组。"
        },
        {
            "file": "MuoniumPlayer-1.20.1-fabric-2.6.0.jar",
            "name": "MuoniumPlayer",
            "desc": "服务器配套客户端/联机组件。"
        },
        {
            "file": "numismatic-overhaul-0.2.18+1.20.jar",
            "name": "Numismatic Overhaul",
            "desc": "硬币与经济系统大修模组。"
        },
        {
            "file": "owo-lib-0.11.2+1.20.jar",
            "name": "oωo (owo-lib)",
            "desc": "UI 与配置框架依赖库。"
        },
        {
            "file": "prefab-fabric-4.8.0.jar",
            "name": "Prefab",
            "desc": "快速建造预制建筑结构模组。"
        },
        {
            "file": "RebornCore-5.8.15.jar",
            "name": "RebornCore",
            "desc": "TechReborn 核心依赖库。"
        },
        {
            "file": "TechReborn-5.8.15.jar",
            "name": "TechReborn",
            "desc": "经典工业科技模组，包含机器、能源与加工产线。"
        },
        {
            "file": "appliedenergistics2-fabric-15.4.12.jar",
            "name": "Applied Energistics 2",
            "desc": "先进的存储与能量管理系统模组。"
        },
        {
            "file": "aeinfinitybooster-fabric-2.1.2+mc1.20.1.jar",
            "name": "AE2 Infinity Booster",
            "desc": "AE2 的无限传输扩展模组。"
        }
    ],
    "optional": [
        {
            "file": "voicechat-fabric-1.20.1-2.6.22.jar",
            "name": "Simple Voice Chat",
            "desc": "游戏内近距离语音聊天模组（推荐安装，支持语音交流）。"
        }
    ]
}

ALLOWED_MOD_FILES = {
    m["file"] for group in MODS_DATA.values() for m in group
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def mask_email(email: str) -> str:
    """将邮箱掩码为 A**************D@xxxx.example.com 格式。"""
    local, _, domain = email.partition("@")
    if not domain:
        return "A**************D@xxxx.example.com"
    if len(local) >= 2:
        masked_local = f"{local[0].upper()}{'*' * 14}{local[-1].upper()}"
    elif len(local) == 1:
        masked_local = f"{local[0].upper()}{'*' * 14}"
    else:
        masked_local = f"A{'*' * 14}D"
    return f"{masked_local}@{domain}"


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt_hex = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        200_000
    ).hex()
    return f"{salt_hex}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, expected_digest = stored_hash.split("$", 1)
    except ValueError:
        return False
    computed = hash_password(password, salt_hex).split("$", 1)[1]
    return secrets.compare_digest(computed, expected_digest)


def resolve_mod_file_path(clean_filename: str) -> Optional[str]:
    """根据干净的文件名在 MODS_DIR 中定位实际 .jar 文件（兼容带 (1) 的文件名）。"""
    safe_name = os.path.basename(clean_filename)
    if safe_name != clean_filename or safe_name not in ALLOWED_MOD_FILES:
        return None
    if not os.path.isdir(MODS_DIR):
        return None

    direct_path = os.path.join(MODS_DIR, safe_name)
    if os.path.isfile(direct_path):
        return direct_path

    stem, ext = os.path.splitext(safe_name)
    for entry in os.listdir(MODS_DIR):
        if entry.endswith(".disabled"):
            continue
        full = os.path.join(MODS_DIR, entry)
        if not os.path.isfile(full):
            continue
        if entry == safe_name or (entry.startswith(stem) and entry.endswith(ext)):
            return full
    return None


def list_main_pics() -> list[str]:
    """扫描主图目录并返回图片 URL 列表。"""
    if not os.path.isdir(PICS_DIR):
        return []
    exts = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
    files = [
        f for f in sorted(os.listdir(PICS_DIR))
        if os.path.isfile(os.path.join(PICS_DIR, f)) and os.path.splitext(f)[1].lower() in exts
    ]
    return [f"/pics/{f}" for f in files]


async def configure_db(db: aiosqlite.Connection) -> None:
    """为已打开的 aiosqlite 连接配置 WAL 模式与并发参数。"""
    await db.execute("PRAGMA journal_mode=WAL;")
    await db.execute("PRAGMA synchronous=NORMAL;")
    await db.execute("PRAGMA busy_timeout=5000;")
    await db.execute("PRAGMA foreign_keys=ON;")


async def get_cooldown_remaining(db: aiosqlite.Connection, email_norm: str, purpose: str) -> int:
    db.row_factory = aiosqlite.Row
    cur = await db.execute(
        "SELECT next_allowed_at FROM email_cooldowns WHERE email = ? AND purpose = ?",
        (email_norm, purpose)
    )
    row = await cur.fetchone()
    if not row:
        return 0
    remaining = (datetime.fromisoformat(row["next_allowed_at"]) - utc_now()).total_seconds()
    return max(0, int(remaining) + (1 if remaining > 0 and remaining % 1 > 0 else 0))


async def set_cooldown(db: aiosqlite.Connection, email_norm: str, purpose: str) -> int:
    next_dt = utc_now() + timedelta(seconds=EMAIL_COOLDOWN_SECONDS)
    await db.execute(
        """
        INSERT INTO email_cooldowns (email, purpose, next_allowed_at)
        VALUES (?, ?, ?)
        ON CONFLICT(email, purpose) DO UPDATE SET
            next_allowed_at = excluded.next_allowed_at
        """,
        (email_norm, purpose, next_dt.isoformat())
    )
    return EMAIL_COOLDOWN_SECONDS


async def send_smtp_html(to_email: str, subject: str, plain_body: str, html_body: str, dev_label: str) -> None:
    if not SMTP_HOST or not SMTP_USER or not SMTP_PASSWORD:
        print(f"[DEV SMTP] {dev_label} -> {to_email}:\n{plain_body}")
        return

    msg = EmailMessage()
    msg["From"] = SMTP_FROM
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

    smtp = SMTP(
        hostname=SMTP_HOST,
        port=SMTP_PORT,
        use_tls=SMTP_USE_TLS,
        timeout=15
    )
    async with smtp:
        await smtp.login(SMTP_USER, SMTP_PASSWORD)
        await smtp.send_message(msg)


async def send_verification_email(to_email: str, code: str) -> None:
    subject = f"[{APP_NAME}] 注册邮箱验证码"
    plain_body = (
        f"你好！\n\n"
        f"你正在注册 {APP_NAME}（服务器地址：{SERVER_ADDR}，不区分大小写）账号。\n"
        f"本次邮箱验证码为：{code}\n"
        f"验证码 10 分钟内有效。如非本人操作，请忽略此邮件。"
    )
    html_body = f"""\
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
</head>
<body style="margin:0;padding:24px;background-color:#0c1017;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;color:#eef2f7;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;margin:0 auto;background-color:#141b26;border:1px solid rgba(255,255,255,0.12);border-radius:14px;overflow:hidden;">
    <tr>
      <td style="padding:24px 28px 12px;">
        <div style="font-size:12px;letter-spacing:1px;color:#38bdf8;font-weight:600;text-transform:uppercase;">{APP_NAME}</div>
        <h2 style="margin:6px 0 0;font-size:20px;font-weight:700;color:#ffffff;">邮箱验证码确认</h2>
      </td>
    </tr>
    <tr>
      <td style="padding:8px 28px 20px;font-size:14px;line-height:1.7;color:#cbd5e1;">
        <p style="margin:0 0 14px;">你好，你正在注册 <strong>{APP_NAME}</strong>（服务器地址：<code>{SERVER_ADDR}</code>，不区分大小写）。请使用下方验证码完成注册：</p>
        <div style="margin:18px 0;padding:18px 16px;text-align:center;background-color:#0b1320;border:2px solid #38bdf8;border-radius:10px;">
          <div style="font-size:12px;color:#94a3b8;margin-bottom:6px;">本次验证码（10 分钟内有效）</div>
          <div style="display:inline-block;padding:6px 18px;border:1px dashed rgba(56,189,248,0.65);border-radius:8px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:30px;font-weight:700;letter-spacing:8px;color:#38bdf8;">{code}</div>
        </div>
        <p style="margin:14px 0 0;font-size:12px;color:#94a3b8;">如非本人操作，请忽略此邮件，账号不会被创建。</p>
      </td>
    </tr>
  </table>
</body>
</html>
"""
    await send_smtp_html(to_email, subject, plain_body, html_body, f"注册验证码 {code}")


async def send_password_reset_email(to_email: str, code: str) -> None:
    subject = f"[{APP_NAME}] 重置密码验证码"
    plain_body = (
        f"你好！\n\n"
        f"你正在申请重置 {APP_NAME}（{SERVER_ADDR}）账号密码。\n"
        f"本次密码重置验证码为：{code}\n"
        f"验证码 10 分钟内有效。如非本人操作，请忽略此邮件。"
    )
    html_body = f"""\
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
</head>
<body style="margin:0;padding:24px;background-color:#0c1017;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;color:#eef2f7;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;margin:0 auto;background-color:#141b26;border:1px solid rgba(255,255,255,0.12);border-radius:14px;overflow:hidden;">
    <tr>
      <td style="padding:24px 28px 12px;">
        <div style="font-size:12px;letter-spacing:1px;color:#f59e0b;font-weight:600;text-transform:uppercase;">{APP_NAME}</div>
        <h2 style="margin:6px 0 0;font-size:20px;font-weight:700;color:#ffffff;">密码重置确认</h2>
      </td>
    </tr>
    <tr>
      <td style="padding:8px 28px 20px;font-size:14px;line-height:1.7;color:#cbd5e1;">
        <p style="margin:0 0 14px;">你好，我们收到了你的密码重置请求。请使用下方重置验证码设置新密码：</p>
        <div style="margin:18px 0;padding:18px 16px;text-align:center;background-color:#1a150b;border:2px solid #f59e0b;border-radius:10px;">
          <div style="font-size:12px;color:#cbd5e1;margin-bottom:6px;">密码重置验证码（10 分钟内有效）</div>
          <div style="display:inline-block;padding:6px 18px;border:1px dashed rgba(245,158,11,0.7);border-radius:8px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:30px;font-weight:700;letter-spacing:8px;color:#fbbf24;">{code}</div>
        </div>
        <p style="margin:14px 0 0;font-size:12px;color:#94a3b8;">如非本人操作，请忽略此邮件，你的原密码保持不变。</p>
      </td>
    </tr>
  </table>
</body>
</html>
"""
    await send_smtp_html(to_email, subject, plain_body, html_body, f"重置验证码 {code}")


async def init_db() -> None:
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)

        cur_mode = await db.execute("PRAGMA journal_mode;")
        mode_row = await cur_mode.fetchone()
        if mode_row:
            print(f"[SQLite] journal_mode = {mode_row[0]}")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                is_banned INTEGER NOT NULL DEFAULT 0,
                ban_reason TEXT NOT NULL DEFAULT '',
                banned_at TEXT,
                created_at TEXT NOT NULL
            )
        """)
        cur = await db.execute("PRAGMA table_info(users)")
        cols = [r[1] for r in await cur.fetchall()]
        if "role" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
        if "is_banned" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN is_banned INTEGER NOT NULL DEFAULT 0")
        if "ban_reason" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN ban_reason TEXT NOT NULL DEFAULT ''")
        if "banned_at" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN banned_at TEXT")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS email_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                purpose TEXT NOT NULL DEFAULT 'register',
                code TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)
        cur_codes = await db.execute("PRAGMA table_info(email_codes)")
        code_cols = [r[1] for r in await cur_codes.fetchall()]
        if "purpose" not in code_cols:
            await db.execute("ALTER TABLE email_codes ADD COLUMN purpose TEXT NOT NULL DEFAULT 'register'")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS email_cooldowns (
                email TEXT NOT NULL,
                purpose TEXT NOT NULL,
                next_allowed_at TEXT NOT NULL,
                PRIMARY KEY (email, purpose)
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS registrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL UNIQUE,
                mc_username TEXT NOT NULL,
                display_name TEXT NOT NULL,
                consent_email INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            )
        """)
        await db.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    yield


app = FastAPI(title=f"{APP_NAME} Portal", lifespan=lifespan)


@app.middleware("http")
async def enforce_http_semantics_and_security_headers(request: Request, call_next):
    # 1. 严格限制修改类接口仅允许 POST
    if request.url.path.startswith("/api/"):
        if request.url.path in (
            "/api/auth/send-code",
            "/api/auth/forgot-password",
            "/api/auth/reset-password",
            "/api/auth/register",
            "/api/auth/login",
            "/api/auth/logout",
            "/api/registrations",
            "/api/admin/set-role",
            "/api/admin/ban-user",
            "/api/admin/unban-user",
            "/api/admin/update-registration",
            "/api/admin/delete-user",
        ) and request.method != "POST":
            return JSONResponse(
                status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
                content={"detail": f"该修改接口仅支持 POST 方法，不支持 {request.method}。"},
                headers={"Allow": "POST"},
            )

        # 2. 对所有非 GET/HEAD 的 /api/ 请求校验 Origin / Referer（同源防护）
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            expected_host = request.headers.get("host")

            def _is_same_host(url_val: Optional[str]) -> bool:
                if not url_val or not expected_host:
                    return False
                try:
                    from urllib.parse import urlparse
                    parsed = urlparse(url_val)
                    return parsed.netloc.lower() == expected_host.lower()
                except Exception:
                    return False

            if origin:
                if not _is_same_host(origin):
                    return JSONResponse(
                        status_code=status.HTTP_403_FORBIDDEN,
                        content={"detail": "跨站请求已被拒绝（Origin 不匹配）。"},
                    )
            elif referer:
                if not _is_same_host(referer):
                    return JSONResponse(
                        status_code=status.HTTP_403_FORBIDDEN,
                        content={"detail": "跨站请求已被拒绝（Referer 不匹配）。"},
                    )

    response = await call_next(request)

    # 3. 统一添加安全响应头
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'self';"
    )
    return response


async def get_current_user(request: Request) -> Optional[dict]:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = serializer.loads(token, max_age=SESSION_MAX_AGE)
        user_id = int(data.get("uid", 0))
    except (BadSignature, SignatureExpired, ValueError, TypeError):
        return None

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """
            SELECT id, username, email, role, is_banned, ban_reason, banned_at, created_at
            FROM users WHERE id = ?
            """,
            (user_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def require_user(user: Optional[dict] = Depends(get_current_user)) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="请先登录后再进行操作。")
    if bool(user.get("is_banned")):
        reason = user.get("ban_reason") or "未说明原因"
        raise HTTPException(status_code=403, detail=f"你的账户已被封禁（原因：{reason}），无法执行此操作。")
    return user


async def require_admin(user: dict = Depends(require_user)) -> dict:
    if user["role"] not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="仅管理员可查看此信息。")
    return user


async def require_super_admin(user: dict = Depends(require_user)) -> dict:
    if user["role"] != "super_admin":
        raise HTTPException(status_code=403, detail="仅超级管理员可执行此操作。")
    return user


def can_actor_manage_target(actor: dict, target: dict) -> tuple[bool, str]:
    """
    权限矩阵校验：
    - super_admin 可管理普通 user 与 admin（不可管理自身或另一 super_admin）
    - admin 仅可管理普通 user（不可管理 admin、super_admin 或自身）
    """
    if actor["id"] == target["id"]:
        return False, "不能对自身执行此管理操作。"
    if target["role"] == "super_admin":
        return False, "不能对超级管理员执行此管理操作。"
    if actor["role"] == "super_admin":
        return True, ""
    if actor["role"] == "admin":
        if target["role"] == "admin":
            return False, "普通管理员不能对其他管理员执行封禁、修改报名或删除操作。"
        return True, ""
    return False, "权限不足。"


class SendCodeRequest(BaseModel):
    email: EmailStr


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_\-\u4e00-\u9fa5]+$")
    email: EmailStr
    password: str = Field(..., min_length=6, max_length=128)
    password_confirm: str = Field(..., min_length=6, max_length=128)
    code: str = Field(..., min_length=4, max_length=10)


class LoginRequest(BaseModel):
    account: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    account: str = Field(..., min_length=1, max_length=128)


class ResetPasswordRequest(BaseModel):
    account: str = Field(..., min_length=1, max_length=128)
    code: str = Field(..., min_length=4, max_length=10)
    new_password: str = Field(..., min_length=6, max_length=128)
    new_password_confirm: str = Field(..., min_length=6, max_length=128)


class RegistrationSubmitRequest(BaseModel):
    mc_username: str = Field(..., min_length=1, max_length=32)
    display_name: str = Field(..., min_length=1, max_length=64)
    consent_email: bool = Field(...)


class SetRoleRequest(BaseModel):
    target_user_id: int
    role: Literal["admin", "user"]


class BanUserRequest(BaseModel):
    target_user_id: int
    reason: str = Field(default="", max_length=200)


class UnbanUserRequest(BaseModel):
    target_user_id: int


class AdminUpdateRegistrationRequest(BaseModel):
    target_user_id: int
    mc_username: str = Field(..., min_length=1, max_length=32)
    display_name: str = Field(..., min_length=1, max_length=64)
    consent_email: bool = Field(default=True)


class DeleteUserRequest(BaseModel):
    target_user_id: int


def render_html_page(filename: str) -> HTMLResponse:
    html_path = os.path.join(BASE_DIR, "static", filename)
    with open(html_path, "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


# ==================== 页面路由（纯 GET 读取/跳转） ====================
@app.get("/", response_class=HTMLResponse)
async def index_page():
    return render_html_page("index.html")


@app.get("/login", response_class=HTMLResponse)
async def login_page(user: Optional[dict] = Depends(get_current_user)):
    if user is not None and not bool(user.get("is_banned")):
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    return render_html_page("login.html")


@app.get("/mods", response_class=HTMLResponse)
async def mods_page(user: Optional[dict] = Depends(get_current_user)):
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    if bool(user.get("is_banned")):
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    return render_html_page("mods.html")


# ==================== 只读查询接口（GET） ====================
@app.get("/api/bootstrap")
async def bootstrap(
    reg_email: Optional[str] = None,
    reset_account: Optional[str] = None,
    user: Optional[dict] = Depends(get_current_user)
):
    is_banned = bool(user.get("is_banned")) if user else False
    my_reg = None
    has_reg_record = False
    reg_valid = False

    if user:
        async with aiosqlite.connect(DB_PATH) as db:
            await configure_db(db)
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT mc_username, display_name, consent_email, updated_at
                FROM registrations WHERE user_id = ?
                """,
                (user["id"],)
            )
            row = await cur.fetchone()
            if row:
                has_reg_record = True
                # 账户被封禁后，报名信息无效
                reg_valid = not is_banned
                my_reg = {
                    "mc_username": row["mc_username"],
                    "display_name": row["display_name"],
                    "consent_email": bool(row["consent_email"]),
                    "updated_at": row["updated_at"],
                    "valid": reg_valid,
                }

    reg_cd = 0
    reset_cd = 0
    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        if reg_email and reg_email.strip():
            reg_cd = await get_cooldown_remaining(db, reg_email.strip().lower(), "register")

        if reset_account and reset_account.strip():
            acc = reset_account.strip()
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT email FROM users WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)",
                (acc, acc)
            )
            urow = await cur.fetchone()
            target_email = urow["email"].strip().lower() if urow else acc.lower()
            reset_cd = await get_cooldown_remaining(db, target_email, "reset")

    effective_auth = bool(user is not None and not is_banned)

    return {
        "server": {
            "name": APP_NAME,
            "address": SERVER_ADDR,
            "case_insensitive_note": "域名不区分大小写，直接输入 MC.JasonYang.xyz 即可连接。",
            "version": MC_VERSION,
            "loader": LOADER,
            "online_mode": ONLINE_MODE,
        },
        "cooldown_seconds": EMAIL_COOLDOWN_SECONDS,
        "cooldowns": {
            "register_remaining": reg_cd,
            "reset_remaining": reset_cd,
        },
        "github_pages_url": GITHUB_PAGES_URL,
        "admins_intro": ADMINS_INTRO,
        "pics": list_main_pics(),
        "authenticated": effective_auth,
        "banned_session": bool(user is not None and is_banned),
        "ban_info": (
            {
                "reason": user.get("ban_reason") or "未说明原因",
                "banned_at": user.get("banned_at"),
            }
            if (user and is_banned) else None
        ),
        "user": (
            {
                "id": user["id"],
                "username": user["username"],
                "email": user["email"],
                "role": user["role"],
                "is_banned": is_banned,
                "ban_reason": user.get("ban_reason") or "",
            }
            if user else None
        ),
        "mods": MODS_DATA if effective_auth else None,
        "my_registration": my_reg,
        "has_registered": has_reg_record,
        "registration_valid": reg_valid,
    }


@app.get("/api/mods")
async def get_mods(user: dict = Depends(require_user)):
    return {"mods": MODS_DATA}


@app.get("/api/mods/download/{filename}")
async def download_mod(filename: str, user: dict = Depends(require_user)):
    file_path = resolve_mod_file_path(filename)
    if not file_path or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="未找到对应的 Mod 文件。")
    return FileResponse(
        path=file_path,
        filename=filename,
        media_type="application/java-archive",
    )


@app.get("/api/admin/overview")
async def admin_overview(admin_user: dict = Depends(require_admin)):
    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row

        cur_users = await db.execute(
            """
            SELECT id, username, email, role, is_banned, ban_reason, banned_at, created_at
            FROM users ORDER BY id ASC
            """
        )
        users_rows = []
        for r in await cur_users.fetchall():
            d = dict(r)
            d["is_banned"] = bool(d["is_banned"])
            users_rows.append(d)

        cur_regs = await db.execute(
            """
            SELECT
                u.id AS user_id,
                u.username AS name,
                u.email AS email,
                u.role AS role,
                u.is_banned AS is_banned,
                u.ban_reason AS ban_reason,
                r.id AS reg_id,
                r.mc_username AS game_name,
                r.display_name AS nickname,
                r.consent_email,
                r.updated_at
            FROM registrations r
            JOIN users u ON u.id = r.user_id
            ORDER BY r.updated_at DESC
            """
        )
        reg_rows = []
        for r in await cur_regs.fetchall():
            user_banned = bool(r["is_banned"])
            reg_rows.append({
                "id": r["reg_id"],
                "user_id": r["user_id"],
                "name": r["name"],
                "email": r["email"],
                "role": r["role"],
                "is_banned": user_banned,
                "ban_reason": r["ban_reason"] or "",
                "game_name": r["game_name"],
                "nickname": r["nickname"],
                "consent_email": bool(r["consent_email"]),
                "updated_at": r["updated_at"],
                "is_valid": not user_banned,
            })

    valid_regs_count = sum(1 for item in reg_rows if item["is_valid"])

    return {
        "viewer_role": admin_user["role"],
        "users_total": len(users_rows),
        "users": users_rows,
        "registrations_total": len(reg_rows),
        "registrations_valid_total": valid_regs_count,
        "registrations": reg_rows,
    }


# ==================== 修改/动作接口（统一 POST） ====================
@app.post("/api/auth/send-code")
async def send_code(payload: SendCodeRequest):
    email_norm = payload.email.strip().lower()

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        rem = await get_cooldown_remaining(db, email_norm, "register")
        if rem > 0:
            raise HTTPException(
                status_code=429,
                detail=f"发送过于频繁，请在 {rem} 秒后再试。"
            )

        code = f"{secrets.randbelow(1_000_000):06d}"
        expires_at = (utc_now() + timedelta(minutes=10)).isoformat()

        await db.execute(
            "UPDATE email_codes SET used = 1 WHERE email = ? AND purpose = 'register' AND used = 0",
            (email_norm,)
        )
        await db.execute(
            """
            INSERT INTO email_codes (email, purpose, code, expires_at, used, created_at)
            VALUES (?, 'register', ?, ?, 0, ?)
            """,
            (email_norm, code, expires_at, utc_now_iso())
        )
        cd = await set_cooldown(db, email_norm, "register")
        await db.commit()

    await send_verification_email(email_norm, code)
    return {"message": "已发送", "cooldown_remaining": cd}


@app.post("/api/auth/forgot-password")
async def forgot_password(payload: ForgotPasswordRequest):
    account_clean = payload.account.strip()
    if not account_clean:
        raise HTTPException(status_code=400, detail="请先在上方输入用户名或邮箱。")

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """
            SELECT id, email, is_banned FROM users
            WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)
            """,
            (account_clean, account_clean)
        )
        user_row = await cur.fetchone()
        if not user_row:
            raise HTTPException(status_code=404, detail="未找到该用户名或邮箱对应的账号。")
        if bool(user_row["is_banned"]):
            raise HTTPException(status_code=403, detail="该账户已被封禁，无法重置密码。")

        email_norm = user_row["email"].strip().lower()
        rem = await get_cooldown_remaining(db, email_norm, "reset")
        if rem > 0:
            raise HTTPException(
                status_code=429,
                detail=f"发送过于频繁，请在 {rem} 秒后再试。"
            )

        code = f"{secrets.randbelow(1_000_000):06d}"
        expires_at = (utc_now() + timedelta(minutes=10)).isoformat()

        await db.execute(
            "UPDATE email_codes SET used = 1 WHERE email = ? AND purpose = 'reset' AND used = 0",
            (email_norm,)
        )
        await db.execute(
            """
            INSERT INTO email_codes (email, purpose, code, expires_at, used, created_at)
            VALUES (?, 'reset', ?, ?, 0, ?)
            """,
            (email_norm, code, expires_at, utc_now_iso())
        )
        cd = await set_cooldown(db, email_norm, "reset")
        await db.commit()

    await send_password_reset_email(email_norm, code)
    masked = mask_email(email_norm)
    return {
        "message": f"已发送重置验证码与说明到“{masked}”（10 分钟内有效）。",
        "masked_email": masked,
        "cooldown_remaining": cd,
    }


@app.post("/api/auth/reset-password")
async def reset_password(payload: ResetPasswordRequest):
    if not secrets.compare_digest(payload.new_password, payload.new_password_confirm):
        raise HTTPException(status_code=400, detail="两次输入的新密码不一致，请重新确认。")

    account_clean = payload.account.strip()
    code_clean = payload.code.strip()

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """
            SELECT id, email, is_banned FROM users
            WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)
            """,
            (account_clean, account_clean)
        )
        user_row = await cur.fetchone()
        if not user_row:
            raise HTTPException(status_code=404, detail="账号不存在。")
        if bool(user_row["is_banned"]):
            raise HTTPException(status_code=403, detail="该账户已被封禁，无法重置密码。")

        email_norm = user_row["email"].strip().lower()
        cur = await db.execute(
            """
            SELECT id, code, expires_at FROM email_codes
            WHERE email = ? AND purpose = 'reset' AND used = 0
            ORDER BY id DESC LIMIT 1
            """,
            (email_norm,)
        )
        code_row = await cur.fetchone()
        if not code_row:
            raise HTTPException(status_code=400, detail="请先点击“忘记密码”获取重置验证码。")

        if datetime.fromisoformat(code_row["expires_at"]) < utc_now():
            raise HTTPException(status_code=400, detail="重置验证码已过期，请重新发送。")

        if not secrets.compare_digest(code_row["code"], code_clean):
            raise HTTPException(status_code=400, detail="重置验证码错误。")

        new_hash = hash_password(payload.new_password)
        await db.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (new_hash, user_row["id"])
        )
        await db.execute("UPDATE email_codes SET used = 1 WHERE id = ?", (code_row["id"],))
        await db.commit()

    return {"message": "密码已重置，请使用新密码登录。"}


@app.post("/api/auth/register")
async def register(payload: RegisterRequest, response: Response):
    if not secrets.compare_digest(payload.password, payload.password_confirm):
        raise HTTPException(status_code=400, detail="两次输入的密码不一致，请重新确认。")

    username_clean = payload.username.strip()
    email_norm = payload.email.strip().lower()
    code_clean = payload.code.strip()

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row

        cur = await db.execute(
            "SELECT id FROM users WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)",
            (username_clean, email_norm)
        )
        if await cur.fetchone():
            raise HTTPException(status_code=400, detail="用户名或邮箱已被注册。")

        cur = await db.execute(
            """
            SELECT id, code, expires_at FROM email_codes
            WHERE email = ? AND purpose = 'register' AND used = 0
            ORDER BY id DESC LIMIT 1
            """,
            (email_norm,)
        )
        code_row = await cur.fetchone()
        if not code_row:
            raise HTTPException(status_code=400, detail="请先获取邮箱验证码。")

        if datetime.fromisoformat(code_row["expires_at"]) < utc_now():
            raise HTTPException(status_code=400, detail="验证码已过期，请重新获取。")

        if not secrets.compare_digest(code_row["code"], code_clean):
            raise HTTPException(status_code=400, detail="验证码错误。")

        cur = await db.execute("SELECT COUNT(*) AS cnt FROM users")
        count_row = await cur.fetchone()
        assigned_role = "super_admin" if (count_row and count_row["cnt"] == 0) else "user"

        pw_hash = hash_password(payload.password)
        now = utc_now_iso()

        try:
            cur = await db.execute(
                """
                INSERT INTO users (username, email, password_hash, role, is_banned, ban_reason, banned_at, created_at)
                VALUES (?, ?, ?, ?, 0, '', NULL, ?)
                """,
                (username_clean, email_norm, pw_hash, assigned_role, now)
            )
            user_id = cur.lastrowid
            await db.execute("UPDATE email_codes SET used = 1 WHERE id = ?", (code_row["id"],))
            await db.commit()
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="用户名或邮箱已存在。")

    token = serializer.dumps({"uid": user_id})
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        path="/"
    )
    return {
        "message": "注册并登录成功！" + ("（你已自动成为超级管理员）" if assigned_role == "super_admin" else ""),
        "user": {"id": user_id, "username": username_clean, "email": email_norm, "role": assigned_role}
    }


@app.post("/api/auth/login")
async def login(payload: LoginRequest, response: Response):
    account_clean = payload.account.strip()

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """
            SELECT id, username, email, password_hash, role, is_banned, ban_reason
            FROM users
            WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)
            """,
            (account_clean, account_clean)
        )
        row = await cur.fetchone()

    if not row or not verify_password(payload.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="用户名/邮箱或密码错误。")

    if bool(row["is_banned"]):
        reason = row["ban_reason"] or "未说明原因"
        raise HTTPException(status_code=403, detail=f"该账户已被封禁（原因：{reason}），无法登录。")

    token = serializer.dumps({"uid": row["id"]})
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        path="/"
    )
    return {
        "message": "登录成功！",
        "user": {"id": row["id"], "username": row["username"], "email": row["email"], "role": row["role"]}
    }


@app.post("/api/auth/logout")
async def logout(response: Response):
    response.delete_cookie(key=COOKIE_NAME, path="/", samesite="lax", secure=COOKIE_SECURE)
    return {"message": "已退出登录。"}


@app.post("/api/registrations")
async def submit_registration(
    payload: RegistrationSubmitRequest,
    user: dict = Depends(require_user)
):
    if not payload.consent_email:
        raise HTTPException(
            status_code=400,
            detail="必须勾选“本人同意提供邮箱做联系用途”才能提交报名。"
        )

    mc_username = payload.mc_username.strip()
    display_name = payload.display_name.strip()
    if not mc_username or not display_name:
        raise HTTPException(status_code=400, detail="Minecraft 用户名和本人昵称/真名不能为空。")

    now = utc_now_iso()
    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        await db.execute(
            """
            INSERT INTO registrations (user_id, mc_username, display_name, consent_email, updated_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                mc_username = excluded.mc_username,
                display_name = excluded.display_name,
                consent_email = 1,
                updated_at = excluded.updated_at
            """,
            (user["id"], mc_username, display_name, now)
        )
        await db.commit()

    return {
        "message": "报名已提交并保存！",
        "registration": {
            "username": user["username"],
            "mc_username": mc_username,
            "display_name": display_name,
            "email": user["email"],
            "consent_email": True,
            "updated_at": now,
            "is_valid": True,
        }
    }


@app.post("/api/admin/set-role")
async def set_user_role(
    payload: SetRoleRequest,
    super_admin: dict = Depends(require_super_admin)
):
    if payload.target_user_id == super_admin["id"]:
        raise HTTPException(status_code=400, detail="不能修改超级管理员自身的角色。")

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, username, role FROM users WHERE id = ?",
            (payload.target_user_id,)
        )
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="目标用户不存在。")
        if target["role"] == "super_admin":
            raise HTTPException(status_code=400, detail="不能修改超级管理员角色。")

        await db.execute(
            "UPDATE users SET role = ? WHERE id = ?",
            (payload.role, payload.target_user_id)
        )
        await db.commit()

    return {"message": f"已将 {target['username']} 的角色更新为 {payload.role}。"}


@app.post("/api/admin/ban-user")
async def ban_user(
    payload: BanUserRequest,
    admin_user: dict = Depends(require_admin)
):
    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, username, role, is_banned FROM users WHERE id = ?",
            (payload.target_user_id,)
        )
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="目标用户不存在。")

        allowed, err_msg = can_actor_manage_target(admin_user, dict(target))
        if not allowed:
            raise HTTPException(status_code=403, detail=err_msg)

        reason_clean = payload.reason.strip()
        banned_at_iso = utc_now_iso()
        await db.execute(
            """
            UPDATE users
            SET is_banned = 1, ban_reason = ?, banned_at = ?
            WHERE id = ?
            """,
            (reason_clean, banned_at_iso, payload.target_user_id)
        )
        await db.commit()

    return {
        "message": f"已封禁账户 {target['username']}，其报名信息已标记为无效。"
    }


@app.post("/api/admin/unban-user")
async def unban_user(
    payload: UnbanUserRequest,
    admin_user: dict = Depends(require_admin)
):
    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, username, role FROM users WHERE id = ?",
            (payload.target_user_id,)
        )
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="目标用户不存在。")

        allowed, err_msg = can_actor_manage_target(admin_user, dict(target))
        if not allowed:
            raise HTTPException(status_code=403, detail=err_msg)

        await db.execute(
            """
            UPDATE users
            SET is_banned = 0, ban_reason = '', banned_at = NULL
            WHERE id = ?
            """,
            (payload.target_user_id,)
        )
        await db.commit()

    return {
        "message": f"已解除账户 {target['username']} 的封禁。"
    }


@app.post("/api/admin/update-registration")
async def admin_update_registration(
    payload: AdminUpdateRegistrationRequest,
    admin_user: dict = Depends(require_admin)
):
    mc_username = payload.mc_username.strip()
    display_name = payload.display_name.strip()
    if not mc_username or not display_name:
        raise HTTPException(status_code=400, detail="Minecraft 用户名和昵称/真名不能为空。")

    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, username, role, is_banned FROM users WHERE id = ?",
            (payload.target_user_id,)
        )
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="目标用户不存在。")

        # 规则：任何 admin 可修改任何用户的报名信息（admin 除外，只有 super_admin 可改任何人的报名信息）
        if admin_user["role"] != "super_admin":
            if target["id"] == admin_user["id"]:
                raise HTTPException(status_code=403, detail="请通过个人报名入口修改自己的报名信息。")
            if target["role"] in ("admin", "super_admin"):
                raise HTTPException(
                    status_code=403,
                    detail="普通管理员不能修改其他 admin 或 super_admin 的报名信息，仅 super_admin 可修改任何人的报名信息。"
                )

        now = utc_now_iso()
        consent_int = 1 if payload.consent_email else 0
        await db.execute(
            """
            INSERT INTO registrations (user_id, mc_username, display_name, consent_email, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                mc_username = excluded.mc_username,
                display_name = excluded.display_name,
                consent_email = excluded.consent_email,
                updated_at = excluded.updated_at
            """,
            (payload.target_user_id, mc_username, display_name, consent_int, now)
        )
        await db.commit()

    return {
        "message": f"已更新 {target['username']} 的报名信息。"
        + ("（提示：该账户当前处于封禁状态，报名信息仍为无效）" if bool(target["is_banned"]) else "")
    }


@app.post("/api/admin/delete-user")
async def delete_user(
    payload: DeleteUserRequest,
    admin_user: dict = Depends(require_admin)
):
    async with aiosqlite.connect(DB_PATH) as db:
        await configure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, username, role FROM users WHERE id = ?",
            (payload.target_user_id,)
        )
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="目标用户不存在。")

        allowed, err_msg = can_actor_manage_target(admin_user, dict(target))
        if not allowed:
            raise HTTPException(status_code=403, detail=err_msg)

        await db.execute("DELETE FROM registrations WHERE user_id = ?", (payload.target_user_id,))
        await db.execute("DELETE FROM users WHERE id = ?", (payload.target_user_id,))
        await db.commit()

    return {
        "message": f"已永久删除账户 {target['username']} 及其关联报名数据。"
    }


if os.path.isdir(PICS_DIR):
    app.mount("/pics", StaticFiles(directory=PICS_DIR), name="pics")

if os.path.isdir(os.path.join(BASE_DIR, "static")):
    app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
