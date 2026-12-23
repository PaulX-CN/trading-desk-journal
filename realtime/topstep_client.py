"""Server-only ProjectX transport. Mutations are deliberately never retried."""

import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import certifi

ROOT = Path(__file__).resolve().parents[1]


class BrokerError(ValueError):
    pass


class Uncertain(BrokerError):
    """The request may have reached the broker. Reconcile, never resubmit."""


class Client:
    base = "https://api.topstepx.com/api/"

    def __init__(self, credential_path=None):
        self.credential_path = credential_path or ROOT / ".secrets/topstepx.json"
        self.context = ssl.create_default_context(cafile=certifi.where())
        self._token = None
        self._expires = 0
        self._auth_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._calls = []

    def _request(self, endpoint, body, token=None, mutation=False):
        with self._rate_lock:
            now = time.monotonic()
            self._calls = [t for t in self._calls if now - t < 60]
            if len(self._calls) >= 170:
                raise BrokerError("接口请求过密，请稍后重试")
            self._calls.append(now)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(
            self.base + endpoint, json.dumps(body, allow_nan=False).encode(), headers
        )
        try:
            with urllib.request.urlopen(request, context=self.context, timeout=12) as response:
                data = json.load(response)
        except urllib.error.HTTPError as exc:
            # Never expose a response body, URL, key or authentication token.
            if mutation and exc.code >= 500:
                raise Uncertain("委托结果待核对，请勿重复提交") from None
            raise BrokerError("TopstepX HTTP " + str(exc.code)) from None
        except (OSError, ValueError):
            if mutation:
                raise Uncertain("连接中断，委托结果待核对，请勿重复提交") from None
            raise BrokerError("TopstepX 暂时无法连接") from None
        if not isinstance(data, dict):
            raise Uncertain("接口结果待核对") if mutation else BrokerError("接口响应无效")
        if data.get("success") is False:
            code = data.get("errorCode")
            if mutation and (
                (endpoint == "Order/place" and code == 6) or ("CloseContract" in endpoint and code == 7)
            ):
                raise Uncertain("委托处理中，请等待成交核对")
            # Codes and endpoint names only; broker messages sometimes echo request data.
            raise BrokerError(f"TopstepX 拒绝请求（{endpoint} · {code}）")
        return data

    def token(self):
        with self._auth_lock:
            if not self._token or time.time() >= self._expires:
                try:
                    secret = json.loads(self.credential_path.read_text())
                    body = {k: secret[k] for k in ("userName", "apiKey")}
                except (OSError, ValueError, KeyError):
                    raise BrokerError("TopstepX 凭据未配置") from None
                data = self._request("Auth/loginKey", body)
                if not data.get("token"):
                    raise BrokerError("TopstepX 认证未返回令牌")
                self._token = data["token"]
                self._expires = time.time() + 23 * 3600
            return self._token

    def call(self, endpoint, body, mutation=False):
        return self._request(endpoint, body, self.token(), mutation)


class Hub:
    """One shared SignalR connection per hub, independent of browser tabs."""

    def __init__(self, client, kind, subscriptions, on_event):
        self.client, self.kind = client, kind
        self.subscriptions, self.on_event = subscriptions, on_event
        self.connected = False
        self.error = ""
        self.stop = threading.Event()
        self.replaced = False
        self.thread = threading.Thread(target=self.run, daemon=True, name="topstep-" + kind)
        self.thread.start()

    def run(self):
        from websockets.sync.client import connect

        delay = 1
        while not self.stop.is_set() and not self.replaced:
            try:
                with connect(
                    "wss://rtc.topstepx.com/hubs/" + self.kind,
                    ssl=self.client.context,
                    additional_headers={"Authorization": "Bearer " + self.client.token()},
                    open_timeout=10,
                    close_timeout=2,
                ) as ws:
                    ws.send('{"protocol":"json","version":1}\x1e')
                    first = ws.recv(timeout=10)
                    if json.loads(first.split("\x1e")[0]).get("error"):
                        raise BrokerError("实时连接握手失败")
                    for i, (target, args) in enumerate(self.subscriptions):
                        ws.send(
                            json.dumps(dict(type=1, invocationId=str(i), target=target, arguments=args))
                            + "\x1e"
                        )
                    self.connected = True
                    self.error = ""
                    delay = 1
                    ping = time.monotonic()
                    while not self.stop.is_set():
                        try:
                            raw = ws.recv(timeout=1)
                        except TimeoutError:
                            raw = ""
                        for part in raw.split("\x1e"):
                            if not part:
                                continue
                            message = json.loads(part)
                            if message.get("type") == 3 and message.get("error"):
                                raise BrokerError("实时订阅被拒绝")
                            if message.get("type") == 7:
                                raise BrokerError("实时连接已关闭")
                            target = message.get("target", "")
                            if target in ("GatewayMarketDataReplaced", "GatewayLogout"):
                                self.replaced = True
                                raise BrokerError("API 实时连接已被其他会话替换，请重新连接")
                            if message.get("type") == 1:
                                self.on_event(target, message.get("arguments", []))
                        if time.monotonic() - ping > 10:
                            ws.send('{"type":6}\x1e')
                            ping = time.monotonic()
            except Exception:
                self.error = "实时连接已被替换" if self.replaced else "实时连接中断，正在重连"
            finally:
                self.connected = False
            self.stop.wait(delay)
            delay = min(delay * 2, 30)
