# 移动爱家 10.13.0 逆向与网页化记录

本文记录本项目从 APK 到可播放网页的技术路线、观察到的证据以及仍未静态还原的部分。

## 1. 样本与壳

| 项目 | 值 |
|---|---|
| 文件 | `移动爱家_10.13.0.apk` |
| SHA-256 | `f5fb1137da15ff4bff411ad2d0270911d85f456f0c3f853e5a720e705fbb0c6d` |
| 包名 | `com.cmri.universalapp` |
| versionName / versionCode | `10.13.0` / `2121010993` |
| minSdk / targetSdk | 21 / 31 |
| 架构 | 仅 `armeabi-v7a` |
| 壳入口 | `com.secneo.apkwrapper.AW`（梆梆 SecNeo） |

APK 共 31,145 个条目。Manifest 有 2,053 个 activity 声明；主 `classes.dex`（约 13.2 MB）和 `classes2.dex`（约 7.5 MB）主要承载 SecNeo 壳及多厂商 SDK 的包装代码。真正业务 DEX 不在普通 `classes*.dex` 中。

### 1.1 外层 `libDexHelper.so`

`lib/armeabi-v7a/libDexHelper.so` 只有 705,434 字节。其 ELF 节表被裁剪、符号表伪装、`.dynamic` 只剩 `NEEDED/SONAME`，但程序头仍可解析出 10 个表项。用 REA 自带的 JADX 查看 `AW/H`，可知 `AW.attachBaseContext` 加载原生壳，真实 Application 为 `com.cmri.universalapp.UniversalApp`。

解析程序头与动态段后定位到：

- `DT_INIT_ARRAY` 位于 vaddr `0x6e54`，两个构造函数为 ARM `0x30cc` 与 Thumb `0x4239`。
- `0x4239` 处的 Thumb 代码先按页回扫内存寻找 ELF 魔数，随后 `dlopen("libc.so")`、`dlsym("sscanf")`，读取 `/proc/self/maps` 定位自身路径，再用 `open/pread/mmap/mprotect` 手工映射内嵌 ELF。
- 内嵌模块在文件里被加密/编码，外层加载器在内存中将其还原后执行。

### 1.2 Unicorn 还原原生运行时

用 Unicorn 2.1.4 + Capstone 5 建了一个最小的 ARM bionic 加载器：映射 PT_LOAD、应用 `R_ARM_RELATIVE`/`R_ARM_GLOB_DAT`/`R_ARM_JUMP_SLOT` 重定位，模拟 `dlopen/dlsym/mmap/mprotect/open/pread/read/fopen/fgets/sscanf/sprintf/memcpy/strlen/__cxa_atexit` 等导入。

执行 `0x4239` 构造链后：

1. 外层壳从自身映射中还原出 618,921 字节的真实原生 ELF（内存镜像 SHA-256 `cd6d9318705620aa3c91948f14c44dc2ed4c47f13287bd84c7c71576be2c3a72`）。
2. 随后映射第二块数据（`p_vaddr 0x9dbb8`），执行内部重定位/初始化。
3. 该真实模块包含 SecNeo 的 ART 运行时劫持逻辑：`OpenCommon`、`Anonymous-DexFile`、`JNI_OnLoad`、`/proc/self/maps` 检测、`FRIDA`/`XPOSED`/`MAGISK` 等字符串，以及：

```text
?BINARY?DEXDATA
LIBDATAJAR
DEXDATA0
%s:classes%d.dex
/data/data/%s/
/data/user/0/%s/
```

因此 `libdatajar.so`（230 MB）是加密业务 DEX 的容器；`libDexHelper.so` 是加载与解密运行时。完整还原所有业务 DEX 需要在 ART 层拦截其解密后的 `OpenCommon/OpenMemory`，或继续模拟其 JNI/ART 调用。本项目没有把“解出真实 DEX”当作交付前提：网页监控所需的协议已经可以通过受控客户端流量与可复现的请求签名独立验证。

> 逆向产物仅保存在本机分析目录，不提交到仓库，也不包含 APK、厂商原生库或任何账号数据。

## 2. 从 App 到网页端：为什么选 YDKJ

移动爱家存在两代接口：

- 旧 `base.hjq.komect.com` + `video.komect.com` 的短信/密码登录、`loginByHJQToken`、`getFlvAddress` 等；
- 新版云看家 YDKJ 网页/小程序体系：`video.komect.com/vss/...`、`video.komect.com/dcs/...`、`h5player-lf.camera.komect.com`。

本项目采用 YDKJ 体系，原因是：

1. 官方本身提供网页端，登录是**扫码确认**，网页不需要接触手机号验证码或账号密码；
2. 会话有 VSS Token、sdToken、refreshToken 多层续期，适合长期运行的服务器；
3. 云回放直接返回 HLS，直播返回标准 MPEG-TS，均可由 FFmpeg 转成浏览器兼容格式；
4. AijiaAppLite（2026-12 仍在更新）已公开其 YDKJ 协议研究，且请求头已对齐 `appVersion=10.13.0`，与本样本版本一致。

## 3. YDKJ 协议要点

### 3.1 扫码登录

```text
POST https://video.komect.com/vss/biz/gateway/auth/login/queryLgToken
body: {"clientId":"YDKJ-WEB","packageName":"com.cmcc.ydkj.web","deviceUuid":"<32hex>"}
→ {"code":0,"data":"http://hsop.komect.com:18080/appdl/redirect.html?token=<qrToken>&..."}

POST https://video.komect.com/vss/biz/gateway/auth/login/authByLgToken
body: {"token":"<qrToken>","deviceUuid":"<同一个>"}
→ 等待: code 202006 等非 0
→ 确认: code 0, data {phone, token(vssToken), expired}
```

实测 `queryLgToken` 成功，返回的二维码 URL 可直接编码成二维码；手机确认前轮询返回等待。本项目把 `qrToken` 留在服务端，浏览器只拿到自己的随机 `qrId`。

### 3.2 三套签名

**A. VSS 网关 HMAC-SHA256**（扫码、回放）

```text
q = 参数按 key 排序后的 key=value&...（encodeURIComponent 风格）
stringToSign = METHOD + "&" + encodeURIComponent("/") + "&" + encodeURIComponent(q)
sign = Base64(HMAC-SHA256(key = VSS_SECRET + "&", data = stringToSign))
```

请求同时携带 `vss-app-key/vss-device-id/vss-device-type/vss-tenant-code/vss-timestamp/vss-nonce/vss-sign`，业务 JSON 原样放在 `content` 并参与签名。

**B. h5player MD5 + 旋转 Base64**（用 VSS Token 换播放 sdToken）

```text
POST https://h5player-lf.camera.komect.com/h5player/api/open/cloud/thirdLogin
params = productKey, account, loginType="BiFang", extra=<compact JSON>, _timestamp
signature = MD5(H5_SECRET + 按 key 排序拼接的 key=value...)
JSON → 从中间切成两半交换 → JS URL 转义 → Base64 → 前面加 10 位随机前缀
form: _paramStr_=<URLEncode(上面结果)>
```

响应同样去掉前 10 位 → Base64 解码 → URL 解码 → 反向旋转 → JSON。本项目用无效探测 Token 调用时，h5player 返回了业务层的 `invalid token`，而不是签名/解码错误，验证了该链路。

**C. 业务 MD5**（设备列表、直播、保活、云台）

```text
把参数（含 time、nonce）按 key 排序，直接拼 key+value，再拼 URL path 与 BIZ_SECRET，取 MD5。
```

不同端点对 `sign/time/nonce` 放 query 还是 body 的排列不同，本项目在 `aijia/sign.py` 分别实现为 `biz_query`、`pc_signed_url`、`web_sign_q`、`web_signed_query`。

### 3.3 设备与直播

```text
GET  /camera/core/api/bind/queryList?sign&time&nonce&user_id&page=0&number=200
     Header: AuthorizationToken: <vssToken>
     → data[]: mac_id, mac_name, mac_model, cloud_status, jwtoken, baseUrl, functionConfig

GET  <baseUrl>/dcs/device/getLiveAddress?macId&nonce&time&sign
     Header: AuthorizationJwtoken: <device.jwtoken>
     → data.flv / data.liveFlv / data.url ... 为连续 TS 或 HLS 地址

POST <baseUrl>/dcs/device/keepLiveAddress?macId&nonce&time&sign
     Header: AuthorizationJwtoken
     → 保活；客户端每 25~30 秒调用一次
```

`cloud_status == 1` 表示云端在线；`functionConfig` 中 `functionId == "1"` 且 `switchKey == "on"` 表示支持云台。

### 3.4 云回放

```text
POST /vss/biz/gateway/camera_stream/appapi/playback/getLiveChannel
body: {macId, startTime:<unix秒>, endTime:<unix秒>}   → data[{start_time,end_time}]

POST /vss/biz/gateway/camera_stream/appapi/playback/createPlayback
body: {macId, startTime:<unix毫秒>, endTime:<unix毫秒>} → data.url（HLS）
```

### 3.5 云台

```text
GET <baseUrl>/dcs/device/ptzControl?action=start&ctrlType=0&direction=<1上/2下/3左/4右>&macId&nonce&time&sign
Header: AuthorizationJwtoken + AuthorizationToken(sdToken) + macId + AppName=hejiaqin + appVersion=10.13.0 + PhoneNum ...
```

仅带设备 jwtoken 时服务端可能返回成功但不执行电机动作；必须同时带 sdToken 与 App 风格请求头。本项目已按此实现。

## 4. 从上游流到浏览器

官方返回的直播为连续 MPEG-TS，编码常见 HEVC（H.265）。Chrome/Firefox 的 MSE 不支持直接解 H.265，且浏览器不原生支持连续裸 TS，因此必须转码：

```text
上游 HTTPS TS ──► FFmpeg (-reconnect, libx264 veryfast zerolatency, AAC)
                  ├─ 1280×720 / 15fps / 2s GOP / ~1.6 Mbps
                  └─ HLS: 2s 分片，保留最近 8 片，omit_endlist
                                  │
浏览器 hls.js ◄── 同源 /streams/<随机ID>/index.m3u8 + seg_*.ts ◄── 本服务
```

回放输入可能是 HLS，FFmpeg 直接读取并转成带 `EXT-X-ENDLIST` 的事件型 VOD 播放列表。项目只转码视频与可选音频，不重新编码云台/对讲等私有协议。

## 5. 验证矩阵

| 项目 | 方法 | 结果 |
|---|---|---|
| VSS 签名正确性 | 对真实 `queryLgToken` 请求，并与固定探测向量做单测 | 通过，返回 `code=0` 与 `redirect.html?token=...` |
| 本项目 QR 接口 | 真实启动服务、网页密码登录、带 CSRF 创建/轮询 | 通过，返回 `waiting/等待手机扫码确认` |
| h5player 编码/签名 | 真实请求 `thirdLogin`，使用无效探测 Token | 到达业务层，返回 `invalid token` |
| 实时转码 | 合成 H.265 MPEG-TS，经本地循环 HTTP 源送入 StreamManager | 通过，输出 H.264 HLS 并持续滚动分片 |
| 回放转码 | 合成 H.264 HLS VOD 送入 playback 模式 | 通过，生成完整 `ENDLIST` 播放列表 |
| 前端播放 | Playwright + Chromium headless，hls.js 播放本地合成 HLS | 两路同时播放，`readyState=4`、1280×720、进度递增 |
| 云回放 UI | Playwright 模拟回放列表与创建接口，播放合成 HLS | 列表显示、选中、播放状态正常 |
| 移动端 | 390×844 视口截图检查 | 无横向溢出、卡片单列 |
| 真实账号全链路 | 需要用户手机扫码确认 | 未在本机执行；由部署者首次扫码后验证 |

## 6. 参考与边界

- [AijiaAppLite](https://github.com/pngdngli/AijiaAppLite)：YDKJ 三套签名、请求头、接口路径、云台与回放流程的一手开源研究；本项目是独立的 Python 服务端与 Web 前端实现。
- [hass-hjq](https://github.com/XiaoMiku01/hass-hjq) / [hass-aijia](https://github.com/geminiwen/hass-aijia)：旧接口与 SecNeo 脱壳背景参考。
- [SecNeo 静态脱壳研究](https://github.com/Evarentha/secneo-static-unpacker-20261108)：梆梆壳的公开逆向方法参考；本样本外层结构不同，实际以本项目记录的 Unicorn 模拟结果为准。

厂商接口可能随时变化。本项目不包含绕过付费、越权访问他人设备或破解视频加密的能力，只把你自己账号已有权限的画面带到你自己的浏览器。
