# Proxy

让 BlueStacks 模拟器（`Pie64` Android 9、`Rvc64` Android 11）默认走宿主机 Shadowsocks（`127.0.0.1:2088`），同时保证百度等国内站点直连可用的完整记录。

另含 2026-12-17 的「手机热点自带 Shadowsocks 代理」（Windows 移动热点 + mihomo TUN，手机连上即默认全程走 VPN）记录，见下文对应章节。

## 本机配置记录（2026-12-16 ~ 12-17，Windows / BlueStacks 5）

### 1. 环境

| 项 | 值 |
| --- | --- |
| 宿主机代理 | Shadowsocks-windows 分支 4.4.1.0，`D:\portable\Shadowsocks\Shadowsocks.exe`，本地端口 `127.0.0.1:2088` |
| 插件 | `obfs-local.exe`（simple-obfs，`obfs=tls`，`obfs-host=baidu.com`），远端 `52.10.124.80:7819` |
| 分流规则来源 | `D:\portable\Shadowsocks\pac.txt`（geosite 生成，含 `@@\|\|domain` 直连白名单 7000+ 条） |
| BlueStacks | 5.22.241.1001，两个实例：`Pie64`（BlueStacks App Player - 9，Android 9，Chrome 129.0.6668.70）和 `Rvc64`（BlueStacks App Player - 11，Android 11，Chrome 131.0.6778.39） |
| BlueStacks 数据目录 | `D:\others\BlueStacks_nxt\Engine\<实例名>\Data.vhdx`（由注册表 `HKLM\SOFTWARE\BlueStacks_nxt` 的 `DataDir` / `UserDefinedDir` 指向，不在 `C:\ProgramData`）；每个实例的 Android 数据完全独立 |
| ADB | `C:\Program Files\BlueStacks_nxt\HD-Adb.exe`，序列号在 `emulator-5554` 和 `127.0.0.1:5555` 之间变化；Rvc64 重启后两个序列号可能同时出现，`ro.serialno` 相同，是同一台设备 |
| Python | `C:\Users\Jackie Pang\AppData\Local\Programs\Python\Python313\python.exe` / `pythonw.exe`（不在 bash PATH 里，要用全路径） |

BlueStacks 使用 QEMU slirp 用户态网络：

* 模拟器内网卡 `eth0` = `10.0.2.15/24`
* 模拟器里的 `10.0.2.2` 映射到**宿主机回环** `127.0.0.1`

所以宿主机监听在 `127.0.0.1:2088` 的 Shadowsocks，在模拟器里就写 `10.0.2.2:2088`。

### 2. 第一步：BlueStacks 全局代理指向 Shadowsocks

```bash
ADB="/c/Program Files/BlueStacks_nxt/HD-Adb.exe"
S="-s emulator-5554"
"$ADB" $S shell "settings put global http_proxy 10.0.2.2:2088"
"$ADB" $S shell "settings put global global_http_proxy_host 10.0.2.2"
"$ADB" $S shell "settings put global global_http_proxy_port 2088"
```

结果：Google 等外网可以访问了，但**百度等国内站点也全部绕到美国节点**，慢、超时甚至弹验证码（`dn.bcebos.com`）。

### 3. Android 全局代理的机制（AOSP 9 源码结论）

* `ConnectivityService.SettingsObserver` **只监听** `Settings.Global.HTTP_PROXY` 这一个 key。
* 写入 `http_proxy=host:port` 后触发 `handleDeprecatedGlobalHttpProxy()`：拆成 host/port → `new ProxyInfo(host, port, "")` → `setGlobalProxy()`；`setGlobalProxy()` 会把 `global_http_proxy_exclusion_list` **清空成空字符串**并重新广播 `PROXY_CHANGE`。
* 只写 `global_http_proxy_host` / `global_http_proxy_port` / `global_http_proxy_exclusion_list` 不会触发代理刷新广播。
* 开机时 `systemReady()` 先 `loadGlobalProxy()`（读 `GLOBAL_HTTP_PROXY_*`），再发 `EVENT_APPLY_GLOBAL_HTTP_PROXY` → 同样走 `handleDeprecatedGlobalHttpProxy()`。所以 `http_proxy` 和 `global_http_proxy_host/port` 要**写一致**，重启才能保留。
* `ProxyInfo.equals` 对 exclusionList 的 null 判断是单向的（`mExclusionList != null && ...`），也是绕过列表方案不可靠的原因之一。

结论：**Android 9 全局代理不支持靠 `settings` 配“国内直连、国外走代理”的绕过列表**，因为一写 `http_proxy` 就被 `setGlobalProxy()` 清掉了。

### 4. 走过的弯路（均已放弃）

| 尝试 | 结果 |
| --- | --- |
| 写 `global_http_proxy_exclusion_list` | 被 `setGlobalProxy()` 清空；单独写又不广播，不生效 |
| Wi-Fi 详情里的“代理”设置（按网络配代理） | 用 `adb shell input tap` 点已连接网络的齿轮，`WifiNetworkDetailsFragment` 启动约 60 ms 就消失（日志 `NO dashboard tiles for WifiNetworkDetailsFrg`），焦点弹回 `WifiSettingsActivity`；“已保存的网络”里 BlueStacks 只有“取消保存/取消” |
| `adb root` / `su` | 模拟器里 shell 是 uid 2000，无 `su`，`adb root` 也没给出 root；`/data/misc/wifi` 无权限，`cmd wifi` 被拒；`svc wifi` 只能开关 |
| 模拟器改 Wi-Fi 配置 | 模拟器网络上报 transport 是 WIFI（SSID `BlueStacks`，Net ID 1），但实际是 `eth0` 的 slirp 网络，没有 root 改不了 `WifiConfigStore` |
| 模拟器里 `nc ... \| head -c 120` 测代理 | 隧道保持不关闭，管道挂住；测试要加 `timeout` 且不要接阻塞管道 |

uid 2000 实际拥有 `CONNECTIVITY_INTERNAL`、`NETWORK_SETTINGS`、`WRITE_SECURE_SETTINGS`，能改全局 `settings`，但改不了 Wi-Fi 配置文件。

### 5. 最终方案：宿主机分流代理

思路：模拟器仍只配一个全局代理，由宿主机决定直连还是走 Shadowsocks。

新建 `D:\portable\BlueStacksProxy\split_proxy.py`（监听 `127.0.0.1:2089`，上游 `127.0.0.1:2088`）：

```text
BlueStacks Chrome (10.0.2.15)
   └─ 全局 HTTP 代理 10.0.2.2:2089
        └─ QEMU slirp 映射到宿主机 127.0.0.1:2089
             └─ split_proxy.py  ── 读 pac.txt 里的 @@||domain 规则 + 内置域名
                  ├─ 命中直连域名（baidu.com 等）──> 宿主机直接连目标
                  └─ 其他（google.com 等）────────> Shadowsocks 127.0.0.1:2088 -> 远端节点
```

脚本要点：

* `load_direct_rules()`：正则从 `D:\portable\Shadowsocks\pac.txt` 提取 `"@@||domain"`，只保留合法主机名（`^[a-z0-9_-]+(\.[a-z0-9_-]+)+$`），加 `BUILTIN_DIRECT` 兜底；当前共 **7230** 条（`python split_proxy.py --dump-rules`）。
* 匹配：`is_direct(host)` 按后缀逐级匹配（`t10.baidu.com` 命中 `baidu.com`）。
* `CONNECT`（HTTPS）：
  * 直连：自己回 `HTTP/1.1 200 Connection Established`，再与目标建 TCP 双向转发
  * 代理：把原始请求转给上游 Shadowsocks
* 明文 HTTP 直连：把绝对 URI 改写成 origin-form（`GET http://host/path` → `GET /path`），去掉 `Proxy-Connection` 等头，强制 `Connection: close`；代理流量原样交给上游。
* 每个请求按 `DIRECT` / `PROXY` 写 `D:\portable\BlueStacksProxy\split_proxy.log`，超过 512 KB 自动截断保留最后 1000 行。
* `allow_reuse_address = False`，防止重复启动时抢占端口。

然后 BlueStacks 全局代理指向分流端口：

```bash
"$ADB" $S shell "settings put global http_proxy 10.0.2.2:2089"
"$ADB" $S shell "settings put global global_http_proxy_host 10.0.2.2"
"$ADB" $S shell "settings put global global_http_proxy_port 2089"
```

### 6. 开机自启（Windows 登录后自动运行）

启动文件夹里创建快捷方式：

* 路径：`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\BlueStacksSplitProxy.lnk`
* 目标：`C:\Users\Jackie Pang\AppData\Local\Programs\Python\Python313\pythonw.exe`
* 参数：`"D:\portable\BlueStacksProxy\split_proxy.py"`
* 起始位置：`D:\portable\BlueStacksProxy`
* 窗口样式：最小化（`pythonw.exe` 本身无控制台窗口）

注意：BlueStacks 现在**所有**网页流量都先到 `10.0.2.2:2089`，分流脚本没启动时 Chrome 会全部打不开。脚本不依赖上游启动顺序（每个请求才去连 2088），所以比 Shadowsocks 先启动也没关系。

### 7. 验证结果（含重启实测）

宿主机 curl（经 2089）：

| 目标 | 结果 |
| --- | --- |
| `https://www.baidu.com/` | 200，约 0.13 s，标题“百度一下，你就知道” |
| `http://www.baidu.com/` | 200，约 0.16 s |
| `https://www.google.com/` | 200，约 1.7 s，标题 Google |

模拟器网络层：

* netcat 经 `10.0.2.2:2089` 发 `CONNECT www.baidu.com:443` 返回 `HTTP/1.1 200 Connection Established`
* `split_proxy.log`：`DIRECT CONNECT www.baidu.com:443`

模拟器 Chrome（重启 Android 后实测）：

* 打开 `https://www.baidu.com/`：首页完整加载、图片正常、无验证码；日志出现 `DIRECT CONNECT t10.baidu.com:443`、`DIRECT CONNECT b.bdstatic.com:443`、`DIRECT CONNECT m.baidu.com:443`、`DIRECT CONNECT ext.baidu.com:443`
* 打开 `https://www.google.com/`：正常加载；日志出现 `PROXY CONNECT www.google.com:443`、`PROXY CONNECT googleads.g.doubleclick.net:443` 等
* Play 服务等后台流量也正常分流：`PROXY CONNECT play.googleapis.com:443`、`PROXY CONNECT android.googleapis.com:443` 等
* `adb reboot` 后代理设置仍在：`http_proxy=10.0.2.2:2089`、`global_http_proxy_host=10.0.2.2`、`global_http_proxy_port=2089`、`global_http_proxy_exclusion_list=`（空）

### 8. 多实例：Rvc64（Android 11）与 “Proxy - 11” 快捷方式

第一轮只配了当时运行的 `Pie64`（Android 9）。之后用桌面快捷方式 `C:\Users\Public\Desktop\Games\Proxy - 11.lnk` 启动时，发现 BlueStacks 不走代理：

```text
"C:\Program Files\BlueStacks_nxt\HD-Player.exe" --instance Rvc64 --cmd launchApp --package "com.google.android.verifier" --source desktop_shortcut
```

根因：`Rvc64` 是**另一个独立实例**（Android 11，SDK 30，显示名 “BlueStacks App Player - 11”），它的 `Data.vhdx` 里没有任何全局代理设置；Android 的 `settings put global` 存在各实例自己的 `Data.vhdx` 中，在 `Pie64` 上配的 `10.0.2.2:2089` 对 `Rvc64` 不生效。`Rvc64` 的网络同样是 `10.0.2.15/24` + NAT 网关 `10.0.2.2`，所以直接照搬同一套配置：

```bash
ADB="/c/Program Files/BlueStacks_nxt/HD-Adb.exe"
"$ADB" -s emulator-5554 shell "settings put global http_proxy 10.0.2.2:2089"
"$ADB" -s emulator-5554 shell "settings put global global_http_proxy_host 10.0.2.2"
"$ADB" -s emulator-5554 shell "settings put global global_http_proxy_port 2089"
```

Android 11 实测要点：

* 全局代理生效路径与 Android 9 类似，logcat 可见 `D ProxyTracker: sending Proxy Broadcast for [10.0.2.2] 2089 xl=`；`dumpsys connectivity | grep -i proxy` 在 Android 11 上查不到内容，不能用来判断是否生效。
* `settings list global | grep -i proxy` 结果与 Pie64 一致：`http_proxy=10.0.2.2:2089`、`global_http_proxy_host=10.0.2.2`、`global_http_proxy_port=2089`、`global_http_proxy_exclusion_list=`。
* 命令里的包名 `com.google.android.verifier` 在 `Rvc64` 里**并未安装**（`pm list packages -3` 为空；Play Store 的包名是 `com.android.vending`），所以这条命令实际只把实例启动到桌面，不打开应用；`Proxy - 9.lnk` 用的是 `--instance Pie64` 加同一个包名。
* 完整关机（`adb shell reboot -p`，`HD-Player.exe` 约 6 秒后退出）再用上述原命令重启，约 21 秒后 ADB 上线，代理设置仍在；启动后的 `cloud.bluestacks.com`、`cdn-icon.bluestacks.com`、`play-fe.googleapis.com`、`www.googleapis.com`、`android.apis.google.com` 等流量全部走 2089。
* 重启后在 Chrome 打开 `https://www.baidu.com/` 与 `https://www.google.com/`，分流日志分别出现 `DIRECT CONNECT www.baidu.com:443`、`DIRECT CONNECT ms.bdstatic.com:443`、`DIRECT CONNECT psstatic.cdn.bcebos.com:443` 和 `PROXY CONNECT www.google.com:443`。
* guest 内协议层直测：
  * `printf 'GET http://www.baidu.com/ HTTP/1.1\r\nHost: www.baidu.com\r\nConnection: close\r\n\r\n' | nc -w 10 10.0.2.2 2089` → `HTTP/1.1 200 OK`（`Server: BWS/1.1`），日志 `DIRECT GET www.baidu.com:80`
  * `printf 'CONNECT www.google.com:443 HTTP/1.1\r\nHost: www.google.com:443\r\n\r\n' | nc -w 5 10.0.2.2 2089` → `HTTP/1.1 200 Connection established`，日志 `PROXY CONNECT www.google.com:443`
* 渲染坑：`Rvc64` 上 Chrome 页面在 `adb exec-out screencap` 里是白屏，但标签标题已变成“百度一下”“Google”，`uiautomator dump` 能读到页面文本（“Google 搜索”“按语音搜索”等）；logcat 反复报 `ERROR:egl_fence_utils.cc(15) Failed to create android native fence sync object` 和 `SyncEGL.cpp:69 eglCreateSync failed with 0x00003004`。这是该实例 Chromium 的 EGL/GPU 渲染问题，不是代理问题——验证 `Rvc64` 网页加载要看标签标题、`uiautomator dump` 或分流日志，不能只看截图。

### 9. 已知坑（重要）

1. **Android 9 全局代理绕过列表不可用**：写 `http_proxy` 会触发 `setGlobalProxy()` 清空 `global_http_proxy_exclusion_list`。要让国内直连只能在代理进程侧分流（本方案），或按网络配 Wi-Fi 代理（BlueStacks 里 Wi-Fi 详情页打不开）。
2. **`http_proxy` 和 `global_http_proxy_host/port` 要写一致**：前者负责即时的代理变更广播，后者负责开机加载，不一致会出现“重启后代理变了/失效”。
3. **BlueStacks 无 root**：uid 2000 有 `WRITE_SECURE_SETTINGS` 等权限但不能读 `/data/misc/wifi`、不能用 `cmd wifi`，`adb root` 也没用；Wi-Fi 网络详情页（`WifiNetworkDetailsFragment`）在 BlueStacks 里启动即闪退，无法配每网络代理。
4. **ADB 序列号会漂移**：重启后可能是 `127.0.0.1:5555`，用 `HD-Adb.exe connect 127.0.0.1:5555` 重连；重启后两个序列号可能同时在线（同一 `ro.serialno`）。
5. **分流脚本必须常驻**：它挂了或没开机自启，BlueStacks 内所有网页都会连不上；改端口/换脚本时记得同步 `http_proxy` 设置。
6. **上游 Shadowsocks 本身会偶发超时**：直连 `127.0.0.1:2088` 实测也会间歇性首包 10~25 秒超时、后续 1.5~2 秒；Google 偶发 `ERR_TIMED_OUT` 是上游节点问题，不是分流层导致，重试或换节点即可。
7. **规则更新**：`pac.txt` 更新后重启 `split_proxy.py` 即可生效（启动时一次性加载）；新增直连域名也可直接加进 `BUILTIN_DIRECT`。
8. **Chrome 里的测试标签页**：验证时用 `am start -a android.intent.action.VIEW -d <url>` 打开页面，会在 Chrome 里新增标签页。
9. **多实例设置互不相通**：`Pie64`（Android 9）与 `Rvc64`（Android 11）各自一份 `Data.vhdx`，`settings put global` 只对当前实例生效；用哪个实例启动，就要在哪个实例里配置（新实例同理）。
10. **验证 Rvc64 网页别只看截图**：Chrome 在 `Rvc64` 上存在 EGL 白屏问题（页面其实已加载），用标签标题、`uiautomator dump` 或 `split_proxy.log` 判断。

### 10. 常用命令

```powershell
$adb = 'C:\Program Files\BlueStacks_nxt\HD-Adb.exe'
$s   = '-s emulator-5554'   # 找不到设备时先 & $adb connect 127.0.0.1:5555

# 查看正在运行的实例（Pie64 / Rvc64）与已装实例
Get-Process HD-Player -ErrorAction SilentlyContinue | Select-Object Id, StartTime
Select-String -Path 'D:\others\BlueStacks_nxt\bluestacks.conf' -Pattern 'installed_images|display_name|adb_port'

# 查看/修改当前实例的全局代理（http_proxy 写入后立即生效；Pie64、Rvc64 各配一次）
& $adb -s emulator-5554 shell "settings list global | grep -i proxy"
& $adb -s emulator-5554 shell "settings put global http_proxy 10.0.2.2:2089"
& $adb -s emulator-5554 shell "settings put global global_http_proxy_host 10.0.2.2"
& $adb -s emulator-5554 shell "settings put global global_http_proxy_port 2089"

# 分流代理
& 'C:\Users\Jackie Pang\AppData\Local\Programs\Python\Python313\python.exe'  'D:\portable\BlueStacksProxy\split_proxy.py' --dump-rules   # direct rules: 7230
& 'C:\Users\Jackie Pang\AppData\Local\Programs\Python\Python313\pythonw.exe' 'D:\portable\BlueStacksProxy\split_proxy.py'              # 后台启动
netstat -ano | findstr ":2088 :2089"
Get-Content 'D:\portable\BlueStacksProxy\split_proxy.log' -Tail 20

# 在模拟器 Chrome 里打开页面并截图
& $adb -s emulator-5554 shell "am start -a android.intent.action.VIEW -d 'https://www.baidu.com/'"
& $adb -s emulator-5554 exec-out screencap -p > shot.png
```

### 11. 回退方法

* 恢复“全部走 VPN”：对每个实例分别把全局代理改回 `10.0.2.2:2088`（`http_proxy=10.0.2.2:2088`、`global_http_proxy_host=10.0.2.2`、`global_http_proxy_port=2088`）。
* 彻底停用分流层：删除启动文件夹里的 `BlueStacksSplitProxy.lnk`，结束 `pythonw.exe` 进程；然后把各实例代理改回 2088 或在 BlueStacks Android 设置里关闭代理。

### 12. 相关文件

* `D:\portable\BlueStacksProxy\split_proxy.py` — 宿主机分流代理脚本
* `D:\portable\BlueStacksProxy\split_proxy.log` — 分流决策日志（`DIRECT` / `PROXY`）
* `C:\Users\Jackie Pang\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\BlueStacksSplitProxy.lnk` — Windows 登录自启快捷方式
* `D:\portable\Shadowsocks\pac.txt` — 直连规则来源（只读，未修改）
* `D:\others\BlueStacks_nxt\Engine\Pie64\Data.vhdx`、`D:\others\BlueStacks_nxt\Engine\Rvc64\Data.vhdx` — 两个实例各自的 Android 数据（全局代理设置保存在这里）
* `D:\others\BlueStacks_nxt\bluestacks.conf` — 实例列表（`installed_images="Pie64,Rvc64"`）、adb 端口、显示名
* `C:\Users\Public\Desktop\Games\Proxy - 11.lnk` / `Proxy - 9.lnk` — 桌面快捷方式（`--instance Rvc64` / `Pie64`，`--package "com.google.android.verifier"`，该包在 Rvc64 未安装）
* Android 全局设置（`Pie64` 与 `Rvc64` 均已写入）：`http_proxy=10.0.2.2:2089`、`global_http_proxy_host=10.0.2.2`、`global_http_proxy_port=2089`

## 手机热点自带 Shadowsocks 代理（2026-12-17，Windows 11 移动热点 + mihomo TUN）

目标：笔记本开一个 Wi-Fi 热点，手机连上后**所有流量默认经 Shadowsocks 节点**（手机侧不做任何代理设置），同时宿主机保持正常联网。

### 1. 环境

| 项 | 值 |
| --- | --- |
| 宿主机 | Windows 11 家庭版 build 26300；日常 shell 是普通（非提权）令牌，脚本内 `Start-Process -Verb RunAs` 自提权（点 UAC「是」） |
| 无线网卡 | `WLAN` = Realtek RTL8852BE WiFi 6（802.11ax PCIe，866.7 Mbps），上行连路由器 `jaccoon07`；另有 Realtek 8822BU USB 网卡（`WLAN 2`，未用）。驱动不支持旧式 `netsh wlan hostednetwork`，但 **Windows 移动热点（Wi-Fi Direct）可用** |
| 移动热点 | 系统里已存的配置：SSID `Jackie-Laptop-Mi`，2.4 GHz（脚本只读取，不修改 SSID/密码）；开启后生成 Wi-Fi Direct 网卡 `本地连接* 2`（Microsoft Wi-Fi Direct Virtual Adapter #2），ICS 网关 `192.168.137.1` |
| 代理内核 | mihomo Meta v1.19.35 windows amd64（go1.26.12，with_gvisor）：`D:\portable\ss-hotspot\mihomo.exe` + `wintun.dll` 0.14.1（amd64，来自 wintun.net；GitHub release 经 NAS 代理 `192.168.1.8:7890` 下载） |
| 节点 | 与 NAS `/volume1/docker/ss-proxy/config.yaml` 相同：SS `52.10.124.80:7819`，`xchacha20-ietf-poly1305`，`obfs-local`（`obfs=tls; obfs-host=baidu.com`）；密码见同目录 `config.yaml`，不在此记录 |
| 脚本目录 | `D:\portable\ss-hotspot\` |

### 2. 最终拓扑（关键：热点上行 = mihomo TUN）

```text
手机（热点客户端 192.168.137.x，无需任何代理设置）
  └─ Windows 移动热点 AP（本地连接* 2，192.168.137.1，Wi-Fi Direct）
       └─ ICS（PRIVATE = 热点网卡；PUBLIC/上行 = Mihomo TUN）
            └─ mihomo TUN（网卡 Meta，198.18.0.1/30，gVisor，auto-route + strict-route）
                 └─ 规则：私网 IP 直连，其余 MATCH → PROXY[ss]
                      └─ ss（obfs=tls / baidu.com）→ 52.10.124.80:7819 → 目标网站

本机流量：默认路由 0.0.0.0/0 → Meta（TUN）→ 同一条链，所以本机也走 SS（出口 IP = 52.10.124.80）
局域网：192.168.1.0/24 在 route-exclude-address 里且规则 DIRECT，本机访问路由器 / NAS 192.168.1.8 仍直连
```

### 3. 核心坑：Windows 默认热点拓扑 + TUN 全局路由会互相打死

**故障现象**（第一次按直觉实现：先用 WinRT 从 WLAN 的 ConnectionProfile 开热点，再起 mihomo TUN）：

* 本机所有网络请求超时（浏览器、SSH 等全断），但 `Test-NetConnection 52.10.124.80 -Port 7819` 直连节点正常 → 不是节点问题。
* `mihomo.out.log` 刷屏（约 1571 条 / 9 分钟）：

  ```text
  [TCP] dial PROXY (match Match/) 198.18.0.1:55060 --> login.live.com:443 error: 52.10.124.80:7819 connect error: dial tcp 52.10.124.80:7819: i/o timeout
  ```

  mihomo 自己发往 SS 服务器的外层连接也超时，系统事件同时出现 `Tcpip 4227`。

**根因**（clash-verge-rev#7739）：移动热点用 ICS 共享时，默认把**物理 WLAN 设为 ICS PUBLIC（共享上游）**、热点网卡设为 PRIVATE；WLAN 被打开 ICS forwarding 后，Windows 的路由会把 mihomo 原本应走 WLAN 的外层连接再次选进 TUN 默认路由 → 回环 → 超时。该 issue 还指出：旧拓扑下手机即使拿到了 fake-ip（198.18.x.x），后续连接也进不了 mihomo，表现成手机"DNS 不通"。

**走过的弯路**：按 #7739 的原型用 COM（`New-Object -ComObject HNetCfg.HNetShare` → `INetSharingConfigurationForINetConnection` → `EnableSharing(0/1)`）把 ICS PUBLIC 从 WLAN 切到 TUN。本机上不可行：

* 非提权时 `EnumEveryConnection` 返回 `$null`；提权后能枚举到 9 个连接；
* 但热点已开启时**所有连接**的 `SharingEnabled` 都是 `False`、`SharingType` 为空——这代 Win11（build 26300）的移动热点（WDI）不体现在传统 ICS 标志位里（#7194 也描述了这种"隐形 ICS"），COM 里看不到也改不了；
* 附带发现：`Get-NetAdapter` 的 GUID 属性名是 **`InterfaceGuid`**，`.Guid` 为空。

**最终做法**（clash-verge-rev#7194）：**先起 TUN，再用 TUN 网卡对应的 ConnectionProfile 调 WinRT 启动热点**，热点就会把 TUN 当成上行互联网连接：

1. 启动 mihomo，等 TUN 网卡出现：`Meta / Meta Tunnel`；
2. `[Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles()` 里找到 **ProfileName = `Meta`** 的配置（与网卡同名）；
3. `[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($metaProfile)` → `StartTetheringAsync()`。

这样热点 NAT 把手机流量直接送进 TUN（mihomo 里看到 `type=Tun` 的连接），mihomo 的外层拨号走 WLAN 也不再被 ICS forwarding 干扰，本机和手机都正常。

**DNS / fake-ip 也能工作**：手机的 DNS 查询（→192.168.137.1:53）由 Windows 热点 DNS 代理代答，其上游查询被 `dns-hijack: any:53` 送进 mihomo，fake-ip 模式返回 198.18.0.x 并把域名映射留在 mihomo；手机随后连 198.18.0.x → ICS → TUN → mihomo 按映射还原出域名 → `MATCH,PROXY`。

### 4. 文件清单（`D:\portable\ss-hotspot\`）

| 文件 | 说明 |
| --- | --- |
| `start.cmd` / `stop.cmd` | 用户入口（双击，调用同目录 ps1，结尾 `pause`） |
| `start.ps1` | 提权后：若热点已在运行先 `StopTetheringAsync` → 重启 mihomo → 等 TUN `Meta` → 找 `Meta` 的 ConnectionProfile → 以 TUN 为上行 `StartTetheringAsync()` → 等 192.168.137.1。普通权限侧轮询提权进程退出后打印日志并做 5 项最终检查（mihomo 进程 / TUN 网卡 / 默认路由 / 热点状态+上行绑定 / 本机出口 IP） |
| `stop.ps1` | 提权后：**先关热点**（它的上行是 TUN）→ 再杀 mihomo（TUN 网卡随进程退出移除，本机恢复直连） |
| `config.yaml` | mihomo 配置（见下节摘要） |
| `mihomo.exe`、`wintun.dll` | mihomo v1.19.35 + wintun 0.14.1 amd64 |
| `last-start.log` / `last-stop.log` | 脚本每次运行的提权侧日志（含热点 SSID/GUID/热点网关/耗时） |
| `mihomo.out.log` / `mihomo.err.log` | mihomo 标准输出/错误日志（`Start-Process -RedirectStandardOutput/Error`） |
| `cache.db` | mihomo 自动生成（本方案未用） |

### 5. config.yaml 要点

```yaml
mixed-port: 7890
allow-lan: true
bind-address: '*'
mode: rule
ipv6: false
external-controller: 127.0.0.1:9090     # 仅本机，用于 curl /connections 排查

tun:
  enable: true
  stack: gvisor
  auto-route: true          # 默认路由指向 TUN（0.0.0.0/0 -> Meta），本机与 ICS 送进 TUN 的流量都被接管
  auto-detect-interface: true
  strict-route: true
  dns-hijack: [any:53]
  route-exclude-address:
    - 192.168.1.0/24        # 家庭局域网（路由器 / NAS 192.168.1.8）
    - 192.168.137.0/24      # 移动热点客户端网段
    - 10.0.0.0/8
    - 172.16.0.0/12         # 含 Hyper-V / WSL 虚拟网卡 172.31.80.1
    - 169.254.0.0/16

dns:
  enable: true
  listen: 0.0.0.0:1053
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  fake-ip-filter: ['*.lan', '*.local', '*.msftconnecttest.com', '*.msftncsi.com']
  default-nameserver: [223.5.5.5, 119.29.29.29]
  nameserver: [https://dns.alidns.com/dns-query, https://doh.pub/dns-query]

proxies:
  - name: "ss"
    type: ss
    server: 52.10.124.80
    port: 7819
    cipher: xchacha20-ietf-poly1305
    password: "..."              # 同 NAS ss-proxy/config.yaml
    plugin: obfs
    plugin-opts: { mode: tls, host: baidu.com }

proxy-groups:
  - { name: "PROXY", type: select, proxies: ["ss"] }

rules:
  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve
  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve
  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve
  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve
  - MATCH,PROXY                  # 其余全部走 Shadowsocks
```

`D:\portable\ss-hotspot\mihomo.exe -t -d D:\portable\ss-hotspot` 可离线校验配置（`config.yaml test is successful`）。

### 6. 脚本实现踩坑（PowerShell 5.1 / WinRT）

1. **`Start-Process -Verb RunAs -Wait` 会等整棵进程树**：提权脚本里 `Start-Process mihomo.exe` 起的子进程不退出，`-Wait` 的调用方就永远卡住（第一次实测卡了 9 分钟直到命令被杀；mihomo 其实 3 秒后就 ready 了）。改为 `-PassThru` 后**只轮询 `$p.HasExited`**（150 秒超时）。
2. **含中文的 `.ps1` 必须存成 UTF-8 with BOM**：PS 5.1 对无 BOM 文件按系统 ANSI（GBK）解析，中文会乱码甚至语法错。
3. **提权进程里 `GetInternetConnectionProfile()` 偶尔返回 `$null`**（遇到一次，同一时刻非提权进程正常）：重试 40×500ms，再兜底遍历 `GetConnectionProfiles()` 取 `GetNetworkConnectivityLevel() -eq 'InternetAccess'` 的配置。
4. **WinRT `GetConnectionProfiles()` 在提权进程里可用**：TUN 起来后能看到名为 `Meta` 的配置（与网卡 `Get-NetAdapter` 的 `.Name` 同名）；脚本按名字匹配，最多等 15 秒。
5. **脚本要幂等**：`start.ps1` 开头若发现 `TetheringOperationalState -eq 'On'`，先 `StopTetheringAsync` 再按标准顺序重启（实测 01:38 在热点已开时重跑 `start.cmd` 正常：停旧热点 → 重启 mihomo → 以 TUN 为上行重开）。
6. **停止顺序反过来**：先 `StopTetheringAsync` 再杀 mihomo，避免热点还指着已消失的 TUN 上行。
7. **不要用「设置」里的开关管理热点**：那样开出来的热点默认以 WLAN 为上行，和 TUN 冲突会让本机断网；一律用 `start.cmd` / `stop.cmd`。若已断网：先在设置里关掉移动热点，本机立刻恢复。
8. 其他：防火墙三档（域/专用/公用）都 ON，**未改任何防火墙规则**；外部控制 API 只监听 `127.0.0.1:9090`；本机 `mixed-port 7890` 与 NAS 的 7890 不冲突（不同主机）。

### 7. 验证结果（2026-12-17 01:34 启动，01:38 重跑 start.cmd 后持续运行至 01:43 检查）

| 检查 | 结果 |
| --- | --- |
| 本机 `curl https://ifconfig.me/ip`（无代理参数） | `52.10.124.80`（= SS 服务器，本机也被 TUN 接管走 SS） |
| 本机 `https://www.baidu.com` | 200，约 1.7 s |
| 默认路由 `Find-NetRoute 8.8.8.8` | `InterfaceAlias = Meta` |
| TUN 网卡 | `Meta / Meta Tunnel`（Wintun），IP 198.18.0.1/30 |
| 热点 | `TetheringOperationalState=On`；`GetConnectionProfiles()` 中有 `Meta`，热点上行绑定 `Meta`，热点网关 192.168.137.1 |
| `mihomo.out.log` | `connect error` **0** 条；`match Match using PROXY[ss]` 603 条（01:34~01:43） |
| 手机已连上 | `ClientCount=1` |
| 手机流量进入 mihomo 的证据（`curl http://127.0.0.1:9090/connections`） | 出现 `"type":"Tun"`、`"sourceIP":"198.18.0.1"`、`"processPath":""`、`"rule":"Match"`、`"chains":["ss"]` 的连接：`vcode-od.vivo.com.cn`、`play-fe.googleapis.com`、`connectivitycheck.gstatic.com`、`mtalk.google.com`、`aloc-offline.amap.com` 等 |

`processPath` 为空 = 本机没有对应进程，即手机流量（ICS 把手机源地址 SNAT 成 TUN 自己的地址 198.18.0.1）。日志样例：

```text
[TCP] 198.18.0.1:54539 --> b.bdstatic.com:443 match Match using PROXY[ss]
[TCP] 198.18.0.1:63130 --> content.rconfig.qq.com:443 match Match using PROXY[ss]
```

> 说明：本机自己的流量同样全部 `MATCH → PROXY[ss]`（设计如此，不是故障）。如果以后想要"热点开着时本机直连、只让手机走代理"，可加按 `IN-TYPE,TUN` + 空进程名区分的规则（#7739 提到 `AND,((IN-TYPE,TUN),(PROCESS-NAME-REGEX,^$)),DIRECT`，需要 `find-process-mode: always`）。

### 8. 常用命令

```powershell
# 启动 / 停止（弹 UAC 点"是"；提权脚本约 6~10 秒完成）
D:\portable\ss-hotspot\start.cmd
D:\portable\ss-hotspot\stop.cmd

# 或绕过 cmd 的 pause 直接跑
powershell -NoProfile -ExecutionPolicy Bypass -File D:\portable\ss-hotspot\start.ps1

# 看脚本 / mihomo 日志
Get-Content D:\portable\ss-hotspot\last-start.log
Get-Content D:\portable\ss-hotspot\mihomo.out.log -Tail 20
(Select-String D:\portable\ss-hotspot\mihomo.out.log -Pattern 'connect error').Count   # 应为 0

# 验证（本机走 TUN -> SS）
curl.exe -s --max-time 15 https://ifconfig.me/ip        # 期望 52.10.124.80
curl.exe -s http://127.0.0.1:9090/connections           # mihomo 控制 API：看本机/手机连接
Get-NetAdapter | Where-Object { $_.Name -match 'Meta|本地连接' }
Find-NetRoute -RemoteIPAddress 8.8.8.8 | Select-Object -First 1 InterfaceAlias   # 期望 Meta

# 只读查看热点状态与已连设备数（非提权）
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType=WindowsRuntime]
$null = [Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType=WindowsRuntime]
$p = [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles() | Where-Object { $_.ProfileName -eq 'Meta' } | Select-Object -First 1
$m = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
$m.TetheringOperationalState; $m.ClientCount
```

### 9. 回退与排障

* 正常停止：`stop.cmd`（先关热点，再停 mihomo；TUN 网卡随进程退出自动移除，本机默认路由回 WLAN）。
* 若已出现"本机断网"（热点以非 TUN 上行方式开着 + TUN 在跑）：**先去 设置 → 网络和 Internet → 移动热点 关掉热点**，本机立即恢复；再停掉 mihomo（`stop.cmd`，或 `Stop-Process -Name mihomo -Force`），然后用 `start.cmd` 重来。
* 彻底移除：停止后删除 `D:\portable\ss-hotspot\` 整个目录即可，无注册表/服务残留（Wintun 虚拟网卡由 mihomo 运行时创建，进程退出即消失）。
* 节点/参数变更：改 `config.yaml` 后重跑 `start.cmd`；若换了 TUN 网卡名（默认 `Meta`），要同步改脚本里按名字匹配的逻辑。

### 10. 相关文件

* `D:\portable\ss-hotspot\` — 全部文件（见第 4 节）
* `D:\portable\ss-hotspot\config.yaml` — 节点参数与 NAS `/volume1/docker/ss-proxy/config.yaml` 一致（SS 52.10.124.80:7819 + obfs-local tls/baidu.com）
* 热点 SSID `Jackie-Laptop-Mi`（2.4 GHz，保存在 Windows 热点配置里）
* 可对照：NAS 192.168.1.8 上的 mihomo `mixed-port 7890`（同一节点，本方案不依赖它）；本机 Shadowsocks-windows `127.0.0.1:2088`（本方案不依赖它）

## References

* AOSP 9 `ConnectivityService.java`（全局代理监听、`handleDeprecatedGlobalHttpProxy`、`setGlobalProxy`、`loadGlobalProxy`）：<https://android.googlesource.com/platform/frameworks/base/+/refs/tags/android-9.0.0_r1/services/core/java/com/android/server/ConnectivityService.java>
* AOSP 9 `ProxyInfo.java`：<https://android.googlesource.com/platform/frameworks/base/+/refs/tags/android-9.0.0_r1/core/java/android/net/ProxyInfo.java>
* Chromium `ProxyConfigServiceAndroid` / `ProxyChangeListener`（Android 系统代理的消费端）：<https://source.chromium.org/chromium/chromium/src/+/main:net/proxy_resolution/proxy_config_service_android.cc>、<https://source.chromium.org/chromium/chromium/src/+/main:net/android/java/src/org/chromium/net/ProxyChangeListener.java>
* QEMU slirp 地址约定（`10.0.2.2` = 宿主机回环）：<https://wiki.qemu.org/Documentation/Networking>
* clash-verge-rev Issue #7739（Windows 移动热点 + Mihomo TUN 冲突分析、ICS 拓扑切换原型）：<https://github.com/clash-verge-rev/clash-verge-rev/issues/7739>
* clash-verge-rev Discussion #7194（WDI 移动热点下用 TUN 网卡 ConnectionProfile 启动热点的解法）：<https://github.com/clash-verge-rev/clash-verge-rev/discussions/7194>
* mihomo TUN 配置文档（`tun.*` 字段）：<https://wiki.metacubex.one/en/config/inbound/tun/>
* WinRT `NetworkOperatorTetheringManager`：<https://learn.microsoft.com/en-us/uwp/api/windows.networking.networkoperators.networkoperatortetheringmanager>
* Win32 `INetSharingConfiguration::EnableSharing`：<https://learn.microsoft.com/en-us/windows/win32/api/netcon/nf-netcon-inetsharingconfiguration-enablesharing>
* wintun（Wintun Userspace Tunnel，mihomo TUN 在 Windows 的驱动）：<https://www.wintun.net/>
