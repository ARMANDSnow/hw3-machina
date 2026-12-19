"""在本机终端单独登录 IST，禁止把账号密码作为命令行参数或写入项目。"""

from getpass import getpass
import json
import os
from pathlib import Path
import stat
import sys
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


HOME = Path.home() / ".config" / "machina"
SESSION = HOME / "ist-session.json"
SETTINGS = HOME / "ist.json"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _private(path, directory=False):
    meta = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if not check(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError("配置及会话仅允许本机当前用户访问")


def config():
    _private(HOME, True)
    _private(SETTINGS)
    data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("gateway"), str):
        raise ValueError("缺少 IST 接口地址")
    gateway = data["gateway"].rstrip("/")
    url = urlsplit(gateway)
    if (url.scheme not in {"https", "http"} or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment or url.path != "/backend/api/v1"
            or url.geturl() != gateway or url.port == 0 or "\\" in gateway
            or any(c.isspace() for c in gateway)):
        raise ValueError("请检查 IST 接口地址")
    data["gateway"] = gateway
    return data


def _fields(info):
    if not isinstance(info, dict):
        raise ValueError("无效的登录响应")
    fields = {k: info[k] for k in ("user_id", "access_token", "refresh_token") if info.get(k) is not None}
    if type(fields.get("user_id")) is int:
        fields["user_id"] = str(fields["user_id"])
    if (not fields.get("user_id") or not fields.get("access_token")
            or not all(isinstance(v, str) and v and v.isascii() and v.isprintable()
                       and not any(c.isspace() for c in v) for v in fields.values())):
        raise ValueError("缺少会话标识")
    return fields


def save_session(gateway, info):
    # 只保存本次登录所需的会话字段，不保留密码、资料或其他响应内容。
    fields = _fields(info)
    fields["gateway"] = gateway
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(HOME, True)
    temp = NamedTemporaryFile("w", encoding="utf-8", dir=HOME, delete=False)
    try:
        with temp:
            json.dump(fields, temp)
        os.replace(temp.name, SESSION)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def session_info(gateway):
    _private(HOME, True)
    _private(SESSION)
    info = json.loads(SESSION.read_text(encoding="utf-8"))
    if not isinstance(info, dict) or info.get("gateway") != gateway:
        raise ValueError("会话与 IST 服务不一致")
    return dict(_fields(info), gateway=gateway)


def authenticate(gateway, username, password):
    if gateway != config()["gateway"]:
        raise ValueError("目标地址与本机配置不符")
    req = Request(gateway + "/auth/login", json.dumps(dict(username=username, password=password)).encode(),
                  headers={"Content-Type": "application/json", "Accept": "application/json"})
    with build_opener(ProxyHandler({}), _NoRedirect()).open(req, timeout=15) as response:
        info = json.loads(response.read(65536))
        if isinstance(info, dict) and "access_token" not in info and "data" in info:
            info = info["data"]
        save_session(gateway, info)


def main():
    if not sys.stdin.isatty():
        print("请在交互式终端中登录。")
        return 1
    try:
        gateway = config()["gateway"].rstrip("/")
        print("智铣 · 登录 IST 课程平台")
        print("目标地址", gateway + "/auth/login")
        if gateway.startswith("http://"):
            print("课程平台使用 HTTP。请核对地址，仅在可信校园网或交大 VPN 中使用。")
        print("密码仅用于本次登录。会话凭据保存在本机 ~/.config/machina 下，限当前用户读取。")
        username = input("IST 用户名（留空退出） ").strip()
        if not username:
            return 1
        password = getpass("IST 密码（输入时不显示） ")
        if not password:
            return 1
        authenticate(gateway, username, password)
        print("登录成功。现在可以关闭此窗口，回到智铣工作台。")
        return 0
    except HTTPError as exc:
        print("IST 未接受本次登录，HTTP", exc.code)
    except (KeyboardInterrupt, EOFError):
        print("已取消登录。")
    except (OSError, KeyError, TypeError, ValueError):
        print("未能建立独立会话，请核对平台配置及校园网连接。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
