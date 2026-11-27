# 逆向笔记 — 青岛水务查账单接口

> 仅供学习与技术交流。以下接口通过抓包自己名下账号的正常请求得到，
> 请勿用于高频爬取或商业用途。

## 小程序路线（本集成采用）

小程序「青水管+」的后端：

```
https://swjt.qdwater.com.cn/qsgj/open-api
```

| 接口 | 说明 |
|---|---|
| `POST /system/auth/check-token` `{}` | token 是否还有效，返回 `{"code":0,"data":true}` |
| `GET /system/users/meter-cards/my` | 名下水表卡列表（自动取第一张，不用手填卡号） |
| `GET /meter-card/{cardId}` | 水表卡详情 |
| `GET /meter-card/{cardId}/details` | 阶梯水价 + `perStore.deposit`（预存余额） |
| `GET /meter-card/{cardId}/bills?startBM=YYYYMM&endBM=YYYYMM&cid={cardId}` | 账单列表 |

鉴权：请求头带 `Authorization: Bearer <JWT>`，同时 `X-MCS-AUTH-TOKEN`
带同一枚 JWT，另有 `X-MCS-CHANNEL: 3` 和 `x-3h-account-type: mcs`。
JWT 有效期 **12 小时**，过期后必须重新获取，服务端没有提供
“用旧 token 换新 token”的接口，登录换 token 发生在微信客户端里
（`wx.login` 换 code），HA 自己发不出微信登录码。

账单结构（示例，具体以实际返回为准）：

- 每两个月出一期账单，每期有两条：水费（`readWater > 0`，一档水费 +
  排污费）和垃圾费（`readWater == 0`，一般为 10 元/月）。
- `bills` 接口的 `startBM` 有个坑：**起始月份不能跨到上一年**，
  比如当年查去年的账单会返回空列表（code 仍为 0）。集成里按
  “当年 1 月起查，查不到再往前一年”处理。

## 公众号 H5 路线（已逆向，未采用）

公众号「青岛水务集团」便民查询的 H5 入口，后端是另一套：

```
https://yxwx.qdwater.com.cn/<网关 GUID>/api/v1/
```

结论是**不如小程序路线**，所以没接进集成：

|  | 小程序 | 公众号 H5 |
|---|---|---|
| 传输 | 明文 JSON | SM2 包 SM4 密钥 + SM4-GCM 全加密 |
| 会话 | JWT，12 小时 | Bff cookie，8 小时 |
| 续期 | wx.login code（要微信） | 微信 OAuth code（要微信） |
| 查账单 | `/meter-card/{id}/bills`（已验证出数） | `/query/getReadFlow`（未验证明文） |

H5 登录是微信 OAuth（`snsapi_base` 静默授权）→ 回调换会话 cookie，
会话 8 小时。每个业务请求都是 POST，请求体是 SM2 加密的 SM4 会话密钥
+ SM4-GCM 密文，加密 SDK 在没抓到的公共 JS 块里。要复现需要重新抓包
拿到 vendor 块，确认网关公钥和信封细节。查账单接口是
`api/v1/query/getReadFlow`（`waterID` 为给水号，`type: 1` 查账单），
验证码只是客户端校验，请求里不带验证码。

H5 只在一种情况下有用：以后小程序接口变了或下线了，再回头用 H5 的
`getReadFlow`。
