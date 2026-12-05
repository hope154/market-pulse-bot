"""Особисті дані користувачів: мова, список активів, алерти, портфель.

Зберігаються ЗАШИФРОВАНИМИ (Fernet, ключ виводиться з токена бота) у файлі users.enc
в окремій гілці «data» репозиторію. Без токена бота прочитати їх неможливо, навіть якщо репозиторій публічний.
Пише лише поллер (через GitHub API з GITHUB_TOKEN), не частіше ніж раз на хвилину.
"""

import base64
import hashlib
import json
import os
import sys
import time

import requests
from cryptography.fernet import Fernet

BRANCH, PATH, API = "data", "users.enc", "https://api.github.com"


def log(msg: str):
    print(msg, file=sys.stderr)


def _fernet() -> Fernet:
    key = hashlib.sha256(b"market-pulse-users:" + os.environ["TELEGRAM_BOT_TOKEN"].encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _repo() -> str:
    return os.environ.get("GITHUB_REPOSITORY", "hope154/market-pulse-bot")


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN', '')}", "Accept": "application/vnd.github+json"}


class Store:
    def __init__(self):
        self.data: dict = {}
        self.sha = None
        self.dirty = False
        self.saved_at = 0.0
        self._branch_ok = False

    # ------------------------------------------------------------ читання
    def load(self) -> "Store":
        try:
            r = requests.get(f"{API}/repos/{_repo()}/contents/{PATH}", params={"ref": BRANCH},
                             headers=_headers(), timeout=20)
            if r.status_code == 200:
                j = r.json()
                self.sha = j["sha"]
                self.data = json.loads(_fernet().decrypt(base64.b64decode(j["content"])))
                print(f"Особисті дані завантажено: користувачів {len(self.data)}")
            else:
                print("Особистих даних ще немає — починаємо з порожніх")
        except Exception as e:  # noqa: BLE001
            log(f"[userdata] load: {str(e)[:150]}")
        return self

    def user(self, cid) -> dict:
        return self.data.setdefault(str(cid), {})

    def touch(self):
        self.dirty = True

    # ------------------------------------------------------------ запис
    def _ensure_branch(self):
        if self._branch_ok:
            return
        base = f"{API}/repos/{_repo()}/git"
        if requests.get(f"{base}/ref/heads/{BRANCH}", headers=_headers(), timeout=20).status_code == 404:
            main = requests.get(f"{base}/ref/heads/main", headers=_headers(), timeout=20).json()["object"]["sha"]
            requests.post(f"{base}/refs", json={"ref": f"refs/heads/{BRANCH}", "sha": main},
                          headers=_headers(), timeout=20)
        self._branch_ok = True

    def save(self, force: bool = False):
        if not self.dirty or (not force and time.time() - self.saved_at < 60):
            return
        try:
            self._ensure_branch()
            blob = _fernet().encrypt(json.dumps(self.data, ensure_ascii=False).encode())
            url = f"{API}/repos/{_repo()}/contents/{PATH}"
            for _ in range(2):
                body = {"message": "data: особисті налаштування (зашифровано)", "branch": BRANCH,
                        "content": base64.b64encode(blob).decode()}
                if self.sha:
                    body["sha"] = self.sha
                r = requests.put(url, json=body, headers=_headers(), timeout=30)
                if r.status_code in (200, 201):
                    self.sha = r.json()["content"]["sha"]
                    self.dirty, self.saved_at = False, time.time()
                    return
                if r.status_code in (409, 422):  # застарілий sha — беремо свіжий і пробуємо ще раз
                    g = requests.get(url, params={"ref": BRANCH}, headers=_headers(), timeout=20)
                    self.sha = g.json().get("sha") if g.status_code == 200 else None
                    continue
                log(f"[userdata] save: HTTP {r.status_code} {r.text[:120]}")
                return
        except Exception as e:  # noqa: BLE001
            log(f"[userdata] save: {str(e)[:150]}")


# ---------------------------------------------------------------- файли в гілці data
def get_file(path: str):
    """(вміст_bytes, sha) файлу з гілки data або (None, None)."""
    try:
        r = requests.get(f"{API}/repos/{_repo()}/contents/{path}", params={"ref": BRANCH},
                         headers=_headers(), timeout=20)
        if r.status_code == 200:
            j = r.json()
            return base64.b64decode(j["content"]), j["sha"]
    except Exception as e:  # noqa: BLE001
        log(f"[data] get {path}: {str(e)[:120]}")
    return None, None


def put_file(path: str, content: bytes, message: str) -> bool:
    """Записати файл у гілку data (кожен запис — окремий коміт з часом: історію не можна непомітно змінити)."""
    if not os.environ.get("GITHUB_TOKEN"):
        return False
    try:
        Store()._ensure_branch()
        url = f"{API}/repos/{_repo()}/contents/{path}"
        _, sha = get_file(path)
        for _ in range(2):
            body = {"message": message, "branch": BRANCH, "content": base64.b64encode(content).decode()}
            if sha:
                body["sha"] = sha
            r = requests.put(url, json=body, headers=_headers(), timeout=30)
            if r.status_code in (200, 201):
                return True
            if r.status_code in (409, 422):
                _, sha = get_file(path)
                continue
            log(f"[data] put {path}: HTTP {r.status_code} {r.text[:120]}")
            return False
    except Exception as e:  # noqa: BLE001
        log(f"[data] put {path}: {str(e)[:120]}")
    return False


def load_state_backup() -> dict:
    raw, _ = get_file("state.enc")
    if not raw:
        return {}
    try:
        return json.loads(_fernet().decrypt(raw))
    except Exception as e:  # noqa: BLE001
        log(f"[data] state.enc: {str(e)[:120]}")
        return {}


def save_state_backup(state: dict) -> bool:
    return put_file("state.enc", _fernet().encrypt(json.dumps(state, ensure_ascii=False).encode()),
                    "data: резервна копія стану (зашифровано)")
