# Reqable 脚本：青水管+小程序 token 自动推给 Home Assistant（v9）
#
# 作用：你在微信里打开一次青水管+小程序，这个脚本看到请求头里的新 token，
# 就自动发给 HA，HA 校验通过后自己换 token、自己刷新账单。
# 你以后再也不用导出 HAR、不用复制粘贴 token。
#
# 工作方式：
#   - 只匹配查账单的请求（URL：https://swjt.qdwater.com.cn/qsgj/open-api/meter-card/*），
#     绑定页的请求不经过脚本。
#   - 推 token 在 onRequest 里同步直接推完再返回（约 0.5 秒，小程序等得起）；
#     onResponse 原样放行（Reqable 每个请求都会调 onResponse，必须定义，
#     否则脚本报错退出、响应被卡住）。
#   - HA 地址用 Tailscale 地址，不走系统代理；60 秒内只推一次，
#     同一个 token 只推一次（推过就打印“token 没变，跳过”）。
#   - 控制台打印说明脚本在跑：推成功打印“token 已推给 HA”，
#     失败打印原因（不影响小程序正常使用）。
#
# v9 修复（2026-12-02）：
#   - 只认 HA 回的 {"ok": true} 才算推成功：以前只看 HTTP 200 就记为
#     “已推”，但 HA 对不存在的 webhook 也回 200，推丢了脚本还以为
#     推成功了，下次打开小程序直接跳过，token 再也推不过去。
#     现在 HA 没收下就不记，下次打开小程序会再推。
#   - 去重键升到 v9：之前被“假成功”记下的那枚 token 会重新推一次，
#     不用手动去 HA 重新配置。
#
# 注意：第一次还得在 HA 里手动加一次集成、贴一次 token（集成已装好），
# 之后就全自动了。token 每 12 小时换一次，换了之后打开一次小程序就自动推新的。

import json
import time
import urllib.error
import urllib.request

# 使用前先改下面 HA_WEBHOOK_URL 这一行（详见 README 第 4.1 步）。
# HA 的 Tailscale 地址 + webhook（集成注册的，地址由水表卡号定死，不用改）
HA_WEBHOOK_URL = "http://<你的 HA 局域网地址>:8123/api/webhook/qd_water_token_<你的水表卡号>"

# 推一次后，60 秒内不再试（不管成功失败）
PUSH_COOLDOWN_SECONDS = 60

# 去重用的记忆键：v9 升过一次，之前被“假成功”记下的 token 会重新推。
LAST_TOKEN_KEY = "qd_water_last_token_v9"
LAST_TRY_KEY = "qd_water_last_try_v9"


def _get_header(request, name):
    """请求头不区分大小写，这里按小写名取，取不到返回空。"""
    try:
        headers = request.headers
        for key in (name, name.lower(), name.upper()):
            try:
                value = headers[key]
            except Exception:
                continue
            if value:
                return value
    except Exception:
        pass
    return ""


def _push_token_to_ha(token):
    """把新 token 推给 HA，HA 回 {"ok": true} 才算成功，失败打印原因返回 False。"""
    try:
        data = json.dumps({"token": token}).encode("utf-8")
        req = urllib.request.Request(
            HA_WEBHOOK_URL,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        # ProxyHandler({})：不走系统代理，直接连 HA，避免请求绕回 Reqable 自己
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=5) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            print("[青水管] HA 回应：", resp.status, body[:100])
            try:
                result = json.loads(body)
            except ValueError:
                result = {}
            if isinstance(result, dict) and result.get("ok") is True:
                print("[青水管] token 已推给 HA")
                return True
            print("[青水管] HA 没收下这个 token（没记为已推，下次打开小程序会再推）")
            return False
    except urllib.error.HTTPError as err:
        try:
            detail = err.read().decode("utf-8", errors="ignore")[:100]
        except Exception:
            detail = ""
        print("[青水管] 推 token 给 HA 失败（不影响小程序）：", err.code, detail)
        return False
    except Exception as err:
        print("[青水管] 推 token 给 HA 失败（不影响小程序）：", err)
        return False


def onRequest(context, request):
    print("[青水管] 脚本触发")
    # 只处理青水管小程序的请求，其他请求原样放过
    token = _get_header(request, "X-MCS-AUTH-TOKEN")
    if not token:
        print("[青水管] 这个请求没有 token，跳过")
        return request

    # token 没变就不用再推（小程序每次打开会发好几条请求，只推一次）
    try:
        last_token = context.env.get(LAST_TOKEN_KEY, "")
        last_try = float(context.env.get(LAST_TRY_KEY, 0) or 0)
    except Exception:
        last_token, last_try = "", 0
    if token == last_token:
        print("[青水管] token 没变，跳过（之前已经推过 HA 了）")
        return request

    # 60 秒内推过就不再试
    if time.time() - last_try < PUSH_COOLDOWN_SECONDS:
        print("[青水管] 60 秒内推过，跳过")
        return request
    try:
        context.env[LAST_TRY_KEY] = str(time.time())
    except Exception:
        pass

    # 同步推：Reqable 每个请求都是一个独立进程，进程退出后台线程就没了，
    # 必须在 onRequest 里直接推完再返回。推一次约 0.5 秒，小程序等得起。
    print("[青水管] 开始推 token")
    if _push_token_to_ha(token):
        try:
            context.env[LAST_TOKEN_KEY] = token
        except Exception:
            pass
    return request


def onResponse(context, response):
    # Reqable 每个请求都会调 onResponse，必须定义，否则脚本报错退出、
    # 响应就被卡住。响应原样放行，什么都不改。
    return response
