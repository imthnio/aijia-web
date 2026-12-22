# 爱家云监控 · Aijia Web

> 把移动爱家（原和家亲）的摄像头搬到浏览器里。一次扫码，之后打开网页就能看直播、云回放，还能控制云台。

![监控台界面](docs/screenshots/dashboard.png)

> 截图使用本地合成测试视频与演示设备数据，不含任何真实账号、摄像头名称或画面。

## 这个项目解决什么

移动爱家 App 每次看监控都要重新打开、等广告、点进设备。本项目在你自己的服务器上复现了爱家云看家（YDKJ）网页端的登录、取流和签名协议，并提供一套自托管的监控台：

- **扫码绑定一次**：网页生成官方登录二维码，用手机上的移动爱家 App 扫码确认即可。之后由服务器保持会话并自动续期。
- **网页直接看直播**：服务端向官方接口获取临时视频流，用 FFmpeg 转成浏览器通用的 H.264/AAC HLS，Chrome、Edge、Firefox、Safari 都能播放。
- **多路同屏**：自动播放第一台在线摄像头，其余点一下就能看；“全部播放”可把在线设备一起打开。
- **云回放**：按日期查询云端录像片段，点击任意一段直接在网页里回放。
- **云台控制**：当前观看的机型支持云台时，画面上方会出现独立控制坞，按住方向键即可转动镜头，也支持键盘 Enter/Space。
- **为公网部署做了防护**：独立访问密码、HttpOnly + SameSite 会话 Cookie、CSRF 校验、登录限速、CSP、随机视频流地址；上游 Token 永远不下发到浏览器。

## 界面：Quiet Signal

UI v2 从零重写，设计系统不是凭感觉搭配：用 **UI/UX Pro Max** 检索并持久化 `Minimalism & Swiss Style`、Smart Home/IoT 调色板与 Plus Jakarta Sans；用 **Liquid Glass 文档**划定材质边界——只有浮动顶栏、回放/确认弹窗、Toast 和移动端菜单使用克制的 CSS 玻璃，视频、卡片、侧栏、表单全部保持实底；再用 **Apple Design** 的可访问性、布局、反馈与 Liquid Glass 审查清单逐轮挑刺返工。

- 自动跟随系统浅色/深色，不提供多余的主题开关。
- 唯一强调色是“信号绿”：只有真正开始播放才显示 LIVE，缓冲时明确显示“缓冲中”，不伪造实时状态。
- 所有可见按钮、方向键、输入与关闭控件至少 44px；键盘焦点清晰可见；退出账号使用带焦点陷阱的确认对话框。
- 支持 `prefers-reduced-motion`（不自动起播，取消脉冲/骨架移动）、`prefers-reduced-transparency`（玻璃降级实底）、`prefers-contrast: more` 与不支持 `backdrop-filter` 的浏览器。

![深色监控台](docs/screenshots/dashboard-dark.png)

完整的契约盘点、设计令牌、Liquid Glass 边界、模块映射、Apple 挑刺返工与浏览器实测见 [docs/UI_REDESIGN.md](docs/UI_REDESIGN.md)。

## 它是怎么工作的

```text
浏览器（hls.js） ── 同源 HTTPS ──► Aijia Web（Python，仅标准库）
                                     │
                 ┌───────────────────┼────────────────────┐
                 ▼                   ▼                    ▼
          爱家 YDKJ 接口        FFmpeg 转码           /data 私有卷
       扫码 / 设备 / 回放 / 保活   H.264 + AAC HLS     会话、HLS 临时分片
                 │                   ▲
                 └── 临时直播/回放 URL ─┘
```

1. 服务器用三套官方签名（VSS HMAC-SHA256、h5player MD5 + 旋转编码、业务/PC MD5）调用爱家云接口。
2. 直播地址返回的是连续 MPEG-TS（常见为 H.265），浏览器不能直接播放；FFmpeg 将其转成 2 秒一片的 H.264 HLS。
3. 浏览器只访问自己服务器上的 `/streams/<随机ID>/index.m3u8`，由 hls.js 通过 MSE 播放。
4. 直播期间每 25 秒自动调用保活接口；页面关闭或闲置 90 秒后自动停止转码并清理分片。

详细逆向记录见 [docs/REVERSE_ENGINEERING.md](docs/REVERSE_ENGINEERING.md)。

## 一键安装

不想手动敲命令？仓库自带两个一键脚本（需 root 运行；重复执行会保留已有密码并更新代码）。

### Docker 版（推荐）

```bash
curl -fsSL https://raw.githubusercontent.com/imthnio/aijia-web/main/install.sh | sudo bash
```

或先克隆再运行：

```bash
git clone https://github.com/imthnio/aijia-web.git
cd aijia-web
sudo bash install.sh
```

脚本会：安装 git/curl/openssl → 缺少 Docker 时自动安装并启动 → 拉取代码到 `/opt/aijia-web`（已存在则 `git pull`）→ 生成 32 位随机访问密码写入 `.env`（`AIJIA_BIND=0.0.0.0`，权限 `600`）→ 执行 `docker compose up -d --build` → 在终端打印访问地址与密码。

可用环境变量覆盖默认值：

```bash
sudo AIJIA_BIND=127.0.0.1 AIJIA_PORT=8787 AIJIA_MAX_WIDTH=960 AIJIA_FPS=12 bash install.sh
```

| 变量 | 默认值 | 作用 |
|---|---|---|
| `INSTALL_DIR` | `/opt/aijia-web` | 代码安装目录 |
| `AIJIA_BIND` | `0.0.0.0` | 对外监听地址；放在 HTTPS 反代后面时改成 `127.0.0.1` |
| `AIJIA_PORT` | `8787` | 对外端口 |
| `AIJIA_MAX_WIDTH` / `AIJIA_FPS` / `AIJIA_VIDEO_BITRATE` | `1280` / `15` / `1600k` | 转码参数 |
| `DOCKER_INSTALL_URL` | `https://get.docker.com` | Docker 安装脚本地址，国内可换镜像源 |

### 裸机 systemd 版（不使用 Docker）

```bash
curl -fsSL https://raw.githubusercontent.com/imthnio/aijia-web/main/deploy/install-native.sh | sudo bash
```

脚本会安装 `python3` 与 `ffmpeg`，创建 `aijia` 系统用户，拉取代码到 `/opt/aijia-web`，写入 `/etc/aijia-web.env`（随机密码，权限 `600`），安装并启动 `aijia-web.service`，数据目录为 `/var/lib/aijia-web`。同样支持 `INSTALL_DIR`、`AIJIA_HOST`（默认 `0.0.0.0`）、`AIJIA_PORT` 环境变量。

> 两个脚本都默认按“`http://服务器IP:8787` 直接访问”配置（`AIJIA_COOKIE_SECURE=0`、`AIJIA_TRUST_PROXY=0`）。准备放到 Caddy/Nginx 后面时，请按下文把监听地址改回 `127.0.0.1`，并开启 `AIJIA_COOKIE_SECURE=1`、`AIJIA_TRUST_PROXY=1`。

## 手动部署（三步上线）

需要一台能访问 `video.komect.com` 的 Linux 服务器，安装 Docker 与 Docker Compose 插件。**不需要数据库、Node.js 或 pip 依赖**。

```bash
git clone https://github.com/imthnio/aijia-web.git
cd aijia-web
cp .env.example .env
# 编辑 .env：把 AIJIA_WEB_PASSWORD 改成你自己的长随机密码
docker compose up -d --build
```

> 直接通过 `http://服务器IP:8787` 访问时，还需把 `.env` 的 `AIJIA_BIND` 从默认的 `127.0.0.1` 改成 `0.0.0.0`，否则外部连不上。

打开 `http://服务器IP:8787`：

1. 输入 `.env` 里设置的访问密码。
2. 用手机上的 **移动爱家 App** 扫描网页上的二维码并确认。
3. 自动进入监控台。第一台在线摄像头会自动开始播放，其余点击即可。

升级：

```bash
git pull && docker compose up -d --build
```

登录会话与配置保存在 Docker 卷 `aijia_data` 中，重建容器不会丢失。

## 推荐：放在 HTTPS 反向代理后面

监控画面不应以明文 HTTP 暴露在公网。推荐让服务只监听 `127.0.0.1:8787`（`.env` 默认值），由 Caddy 自动申请证书并反代：

```bash
# 1. 把 deploy/Caddyfile 里的 cam.example.com 改成你的域名并指向本机 8787
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy

# 2. 让会话 Cookie 只通过 HTTPS 发送，并让登录限速按真实客户端 IP 计数
#    在 .env 中设置 AIJIA_COOKIE_SECURE=1 和 AIJIA_TRUST_PROXY=1
docker compose up -d
```

之后访问 `https://cam.example.com`。Nginx 用户等价配置为 `proxy_pass http://127.0.0.1:8787;`，并把 `X-Forwarded-Proto` 设为 `$scheme`、`X-Forwarded-For` 设为 `$proxy_add_x_forwarded_for`（配合 `AIJIA_TRUST_PROXY=1`）。

> 如果确实要直接通过 `http://IP:8787` 访问，把 `.env` 的 `AIJIA_BIND` 改为 `0.0.0.0`，并保持 `AIJIA_COOKIE_SECURE=0`。同时请在防火墙/安全组限制来源 IP。

## 不使用 Docker 的本地运行

要求 Python 3.9+ 和带 `libx264`、`aac` 编码器的 FFmpeg：

```bash
# macOS: brew install ffmpeg
# Debian/Ubuntu: sudo apt-get install -y python3 ffmpeg
AIJIA_WEB_PASSWORD='换成你的长随机密码' python3 server.py
```

打开 <http://127.0.0.1:8787>。不设置 `AIJIA_WEB_PASSWORD` 时，首次启动会生成随机密码并只在终端打印一次；忘记密码可删除 `data/config.json` 后重启（同时会清除网页登录会话）。

裸机长期运行可参考 [deploy/aijia-web.service](deploy/aijia-web.service)（systemd），或直接运行 `sudo bash deploy/install-native.sh` 一键安装；密码放在 `/etc/aijia-web.env` 的 `AIJIA_WEB_PASSWORD=...` 中；需先创建同名的 `aijia` 系统用户，数据目录 `/var/lib/aijia-web` 由 systemd 的 `StateDirectory` 自动创建（权限 0700）。

## 使用说明

| 操作 | 说明 |
|---|---|
| 观看直播 | 点击画面或“观看直播”。右上角可静音/取消静音、全屏、停止。 |
| 全部播放 | 依次启动所有显示为在线的摄像头；同时转码多路会线性增加 CPU 占用。 |
| 云回放 | 点击卡片上的“云回放”，选择日期，再点某一段录像。回放由爱家云端提供，只显示云端实际存在的录像。 |
| 云台 | 仅支持云台的机型显示方向盘。按住方向键会每 450ms 发送一次转动指令，松手即停。 |
| 刷新设备 | 停止当前全部视频流并重新读取设备列表、在线状态和云台能力。 |
| 锁定 | 退出网页访问会话，但保留服务器上的爱家账号绑定；再次输入网页密码即可回来。 |
| 退出爱家账号 | 停止视频并删除服务器保存的登录凭据，下次需要重新扫码。 |

### 配置项

| 环境变量 | 默认值 | 作用 |
|---|---|---|
| `AIJIA_WEB_PASSWORD` | 首次启动随机生成 | 网页访问密码，建议至少 16 位随机字符 |
| `AIJIA_HOST` / `AIJIA_PORT` | `127.0.0.1` / `8787` | 监听地址与端口（Docker 内固定为 `0.0.0.0:8787`） |
| `AIJIA_DATA_DIR` | `./data`（Docker 为 `/data`） | 会话、配置、临时 HLS 分片的存放目录 |
| `AIJIA_COOKIE_SECURE` | `0` | HTTPS 部署时设为 `1` |
| `AIJIA_TRUST_PROXY` | `0` | 放在可信反向代理后设为 `1`，登录限速按 `X-Forwarded-For` 最右客户端 IP 计数；直接暴露服务时保持 `0` |
| `AIJIA_MAX_WIDTH` | `1280` | 转码输出宽度，越小越省 CPU |
| `AIJIA_FPS` | `15` | 转码输出帧率 |
| `AIJIA_VIDEO_BITRATE` | `1600k` | H.264 目标码率 |
| `AIJIA_LIVE_IDLE` | `90` | 直播无分片请求多少秒后自动停止 |
| `AIJIA_PLAYBACK_IDLE` | `900` | 回放闲置多少秒后自动停止 |
| `FFMPEG_BIN` | 自动查找 | 指定 ffmpeg 可执行文件路径 |
| `AIJIA_V1_RELAY_ROUTES` | 空 | 可选的中继出口线路，逗号分隔，如 `socks5://user:pass@host:1080,http://host:3128`。服务器直连 `wsrelay.blurams.cn:50843` 被主机商或上游网络拦截时使用；到中继的流量仍由 TLS 端到端校验。 |
| `AIJIA_V1_RELAY_URL` / `AIJIA_V1_RELAY_PUBLIC_URL` | `wss://wsrelay.blurams.cn:50843/` | 服务端与浏览器直连回退使用的 V1 云台中继地址，通常无需修改。 |

### 服务器资源

转码是主要开销。`veryfast`、720p/15fps 下每路直播通常占约 1 个现代 CPU 核心的一部分；低配 VPS 建议：

- 只同时看 1～2 路，其余摄像头用“观看直播”按需开启；
- 把 `AIJIA_MAX_WIDTH` 降到 `960` 或 `854`，`AIJIA_FPS` 降到 `12`；
- 1 核 1G 的机器可以运行控制台，但多路同时转码不现实；2 核 2G 起更稳妥。

云回放需要等 FFmpeg 拉取并转码，开始播放通常需要几秒。首次打开直播也会有几秒建立连接的延迟。

## 隐私与安全

- 不内置任何账号、Token、Cookie 或密钥；访问密码只保存 PBKDF2-SHA256 哈希。
- 爱家 Token 保存在数据目录的 `session.json`（权限 `0600`）中，只用于服务器向官方接口发起请求，不会出现在任何 API 响应或前端代码里。
- 视频流路径含 96 位随机 ID，并且仍然要求网页登录 Cookie；未登录访问 `/streams/...` 返回 401。
- 所有修改类 API 都要求 `X-CSRF-Token`；Cookie 使用 `HttpOnly; SameSite=Strict`。
- 前端没有内联脚本、没有第三方 CDN 请求；hls.js 与二维码生成器已本地化在 `static/vendor/`。
- Docker 镜像以非 root 用户运行，移除了全部 Linux capabilities。
- 临时 HLS 分片只存在数据卷 `streams/` 下，停止后立即删除；服务重启时会清理残留目录。

## 验证情况

已实际执行并通过：

- `python3 -m unittest discover -s tests -v`：签名向量、h5 编解码、URL 签名、访问密码哈希、直播地址提取等单元测试。
- `AIJIA_LIVE_TEST=1`：真实调用爱家 `queryLgToken` 成功返回登录二维码地址；本项目服务端 `/api/account/qr` 同样成功生成二维码，轮询接口正常返回等待扫码。
- h5player `thirdLogin` 使用无效探测 Token 得到业务层 `invalid token`，说明 h5 MD5 签名与旋转编码被网关接受。
- FFmpeg 4.4：把合成的 H.265 MPEG-TS 测试流成功实时转成 H.264/AAC HLS；VOD 回放转码正常写出 `EXT-X-ENDLIST`。
- Playwright（Chromium headless）：真实加载页面与 CSP，无 console 错误；模拟已登录账号后，两路直播同时播放（1280×720）、云台按钮、云回放列表与播放均正常；390px 手机视口无横向溢出。

UI v2 的补充实测：1440×1000、820×1100、390×844、375×667 浅深色均渲染通过；两路 HLS 同时播放、PTZ 键盘与指针、桌面/平板/手机云回放、确认对话框、移动菜单、加载骨架、空态、502、流启动失败、二维码过期恢复、减少动态/透明度/增强对比度均通过；axe-core 4.10.2 在 7 个状态 0 violations；Apple `contrast.mjs` 计算的 57 组文字/背景（含玻璃最坏透底）全部 ≥4.5:1。明细与截图见 [docs/UI_REDESIGN.md](docs/UI_REDESIGN.md)。

**未能在本机替你完成的验证**：真实爱家账号的扫码确认需要你的手机，因此设备列表、真实直播地址、真实云录像与云台转动尚未用真实账号逐项实测。它们的接口路径、参数、签名和请求头按公开逆向资料及 10.13.0 客户端行为实现，错误会在页面明确提示。若你的账号/机型返回字段不同，欢迎带脱敏日志提 Issue。

## 已知限制

- 这是非官方项目，爱家接口升级后可能需要适配；不同摄像头/固件的能力和字段可能不同。
- 云回放只包含云端实际保存的录像；没有云存储或未开启云录像的设备不会出现片段。
- 语音对讲走运营商私有实时协议，本项目不支持；仅支持观看、回放和云台方向控制。
- 服务器必须能直接访问爱家云接口，且你的账号需已在手机 App 正常登录、设备已绑定。
- 只应绑定你自己合法拥有的账号与设备；请遵守服务协议与当地法律。

## 致谢

- [pngdngli/AijiaAppLite](https://github.com/pngdngli/AijiaAppLite)：对 YDKJ 云看家登录、签名、取流与回放的协议研究，为本项目提供了关键协议参考。
- [XiaoMiku01/hass-hjq](https://github.com/XiaoMiku01/hass-hjq)、[geminiwen/hass-aijia](https://github.com/geminiwen/hass-aijia)：早期对移动爱家/和家亲接口的 Home Assistant 逆向资料。
- [hls.js](https://github.com/video-dev/hls.js)（Apache-2.0）与 [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator)（MIT）：已内置，许可证见 `static/vendor/`。

## License

[MIT](LICENSE)
