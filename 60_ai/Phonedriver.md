# Phonedriver

给 AI agent 一台手机的操作层：读取屏幕无障碍树、点击、等待界面稳定，支持 Android（真机/模拟器）与 iOS（模拟器/真机）。AGPL-3.0，无账号、无遥测。

## 本机安装记录（2026-12-15，Windows / Node 24.15 / npm 11.12）

### 1. 安装 CLI

```powershell
npm install -g phonedriver --no-audit --no-fund
```

npm 包只是个启动器：首次运行才去 GitHub Releases 下载对应平台的二进制（约 45 MB），校验 SHA-256 后缓存。

缓存位置：`%LOCALAPPDATA%\phonedriver\npm\0.2.1\x86_64-pc-windows-msvc\phonedriver.exe`

### 2. 首次运行下载失败（ECONNRESET）

直接跑 `phonedriver --version` 报：

```bash
phonedriver: download failed: fetch failed (ECONNRESET: read ECONNRESET)
```

原因：本机访问 GitHub Releases 需要走代理（直连 `github.com:443` 会超时）。系统 PAC 指向 `127.0.0.1:2088`，该端口是可用的 HTTP 代理。

解决：Node 24 支持 `NODE_USE_ENV_PROXY`，让 fetch 走代理即可：

```powershell
$env:NODE_USE_ENV_PROXY='1'
$env:HTTPS_PROXY='http://127.0.0.1:2088'
$env:HTTP_PROXY='http://127.0.0.1:2088'
phonedriver --version   # 首次会下载并缓存，之后不再需要代理
```

### 3. 检查环境

```powershell
phonedriver doctor
```

本机结果（最终态，见第 6、7 节）：

| 检查项 | 结果 |
| --- | --- |
| adb | warn，未安装（只影响 Android，本次跳过） |
| ios usbmuxd | ok，1 台 iPhone |
| iPhone 配对 | ok，iPhone17,3 iOS 27.3，tier=coredevice，USB 连接 |
| Developer Mode | ok，已开启 |
| runner（dev.phonedriver.runner.xctrunner.*） | ok，已安装 |
| developer disk image | ok，已挂载（用 pymobiledevice3 挂的） |

### 4. 挂载 iOS 开发者磁盘映像（phonedriver 自带方式失败）

```powershell
phonedriver ios setup --download-ddi
```

DDI 从 `doronz88/DeveloperDiskImage`（pinned commit）下载，需要代理；挂载阶段反复失败：

```bash
00008140-001405293A02801C developer disk image: mounting (asks Apple's signing server for this device's ticket)
fail ... developer disk image: device ios:00008140-001405293A02801C disconnected
```

已尝试且无效：

* 手机解锁、亮屏、关闭自动锁定后重试（多次）
* `phonedriver daemon stop` 后重启守护进程再重试
* 带/不带 `HTTPS_PROXY` 各试一遍
* `RUST_LOG=debug`、`PHONEDRIVER_TRACE*` 均无额外日志输出
* 导入 Apple 根证书修复 TLS 之后，仍报同一句 `disconnected`

定位过程：

* 用 `netstat` 抓连接发现确实有一条 `-> 17.171.47.17:443`（Apple 段），说明挂载流程会去请求 Apple TSS；失败约 1 秒返回，phonedriver 把这类失败统一显示成 `disconnected`，看不出真实原因。
* 守护进程的细节只能从 `%USERPROFILE%\.phonedriver\traces\*.jsonl` 看到阶段耗时（如 `phases: connect 1066ms, device 2025ms`），没有错误详情。

### 5. 修复本机证书链（Apple 根证书缺失）

现象：本机 Windows 证书库中 Apple 证书数为 **0**，导致

```text
curl https://gs.apple.com/   -> schannel SEC_E_UNTRUSTED_ROOT
node fetch gs.apple.com      -> self-signed certificate in certificate chain
```

`www.apple.com`、`developerservices2.apple.com` 正常（非 Apple 自签根），只有 `gs.apple.com` / `gsa.apple.com` / `ppq.apple.com` 失败。

修复：从 `gs.apple.com` 的证书链里取出根证书（subject `C=US O=Apple Inc. OU=Apple Certification Authority CN=Apple Root CA`，SHA-1 `61:1E:5B:66:2C:59:3A:08:FF:58:D1:4A:E2:24:52:D1:98:DF:6C:60`，与 Apple 官方根指纹一致），导入当前用户受信任根：

```powershell
certutil -addstore -user Root "$env:TEMP\AppleRootCA.cer"
# 验证
curl.exe -sS -o NUL -w "%{http_code}`n" https://gs.apple.com/    # 403 = 握手通了（TSS 需要 POST 参数）
```

用 `-user` 不需要管理员权限，撤销：`certmgr.msc` → 受信任的根证书颁发机构 → 删除 Apple Root CA。

### 6. 换工具挂载 DDI（成功）

phonedriver 自带的挂载路径在 iOS 27.2.1 上过不去，改用 pymobiledevice3（临时 venv，不污染项目）：

```powershell
python -m venv "$env:TEMP\pymd3"
& "$env:TEMP\pymd3\Scripts\pip.exe" install -q pymobiledevice3
& "$env:TEMP\pymd3\Scripts\pymobiledevice3.exe" usbmux list
$env:HTTPS_PROXY='http://127.0.0.1:2088'; $env:HTTP_PROXY='http://127.0.0.1:2088'
& "$env:TEMP\pymd3\Scripts\pymobiledevice3.exe" mounter auto-mount --udid 00008140-001405293A02801C
```

关键日志：

```text
Trying again over a no-root userspace tunnel since RSD is required for this command
Downloading the Cryptex1 DeveloperDiskImage
Sending TSS request...
response successfully received
DeveloperDiskImage mounted successfully
```

注意：iOS 17+ 需要 RSD 隧道，`auto-mount` 会用 userspace 隧道；下载 Cryptex1 镜像必须带代理，不带会无声挂住（进程 0 CPU、无输出、无日志）。

挂载后 `phonedriver doctor --device ios:...` 全部 ok：

```text
ok  paired               iPhone17,3 iOS 27.2.1, tier coredevice, over USB
ok  developer mode       on
ok  developer disk image mounted
ok  runner               installed as dev.phonedriver.runner.xctrunner.VFU4GB2B2J
```

设备重启会卸载 DDI，需要重新跑一次 `mounter auto-mount`。

### 7. runner 卡住的真正原因：手机上有个授权框（已解决）

重插设备后发现 `ProductVersion` 变成 **27.3**（BuildVersion 24C69，之前是 27.2.1 / 24B156）——期间 iPhone 完成了一次系统升级，所以 USB 掉线、DDI 也失效了。

升级后重新 `mounter auto-mount` → `doctor` 全 ok，但 `snapshot` 仍 60s 超时，runner 日志停在：

```text
Creating future for 'enabling automation mode' with timeout 60.00
```

打开 `PHONEDRIVER_IOS_TIER=coredevice`（iOS 27 的 opt-in 路径，文档里写默认关闭）后 `snapshot`/`screenshot` 就能用，屏幕显示：

```text
Enter iPhone Passcode for
"XCTest"
Enable UI Automation
```

也就是 iOS 在等**人手输入锁屏密码**来授权 XCTest 的 UI 自动化。phonedriver 明确不输入密码、不碰 Face ID，所以这一步只能人来做。在手机上输入锁屏密码并允许之后，默认 tier 立刻恢复正常：

```console
$ phonedriver snapshot
device ios:00008140-001405293A02801C · iPhone17,3 · iOS 27.3 · 393x852pt · portrait
app com.apple.springboard
@e1 button "Weather" "Widget"
@e3 group "Haidian, Current Location, -7° Celsius, Cloudy, ..."
@e28 button "Chrome"
@e29 button "Learn folder" "9 apps"
```

`phonedriver find "Chrome"`、`phonedriver screenshot` 均正常，`doctor` 全绿（`tier coredevice`）。

### 8. 已知坑（重要）

1. **iOS 升级或设备重启会卸载 DDI**，此时所有命令报 `disconnected` / `device refused connection`，重新跑一次 `pymobiledevice3 mounter auto-mount --udid <UDID>` 即可（升级到 27.3 后 DDI 版本也会变）。
2. **首次授权 UI 自动化要人手输入锁屏密码**，不输入就一直卡在 `enabling automation mode` 60s 超时。
3. phonedriver 自带的 `ios setup` 挂载 DDI 在 iOS 27.3 上会失败（统一显示 `disconnected`），目前用 pymobiledevice3 绕过。
4. Git 下载（phonedriver 二进制、DDI、pip 包）都要带 `HTTPS_PROXY=http://127.0.0.1:2088`，否则直接超时或 `ECONNRESET`。
5. 本机证书库原本没有 Apple 根证书，`gs.apple.com` 无法握手（已导入当前用户受信任根修复）。
6. 免费 Apple ID 签的 runner 只有 **7 天**有效期，过期后需要重新签（Sideloadly）或在有 Mac 的环境重新 setup。
7. 备用路线：装 adb 走 Android——`phonedriver doctor --install-adb`（下载 Platform-Tools 37.0.3，等于接受 Android SDK 许可）。

## 常用命令

```powershell
phonedriver devices              # 设备列表、tier、租约
phonedriver doctor               # 环境体检
phonedriver snapshot             # 当前屏幕，元素编号 @e1/@e2...
phonedriver tap '@e10'           # 按编号点击；PowerShell 必须加引号，否则 @e10 被当成 splat
phonedriver find "Chrome"        # 按文本查元素
phonedriver press home           # 回到主屏，顺手返回上一屏的 diff
phonedriver screenshot           # 截图
phonedriver ios setup            # 准备物理 iPhone
phonedriver wifi on              # iPhone 走 Wi-Fi，可拔线
phonedriver daemon stop          # 停守护进程
```

端到端验证过的流程（2026-12-15，iPhone17,3 / iOS 27.3）：

```console
> phonedriver snapshot
app com.apple.springboard
@e1 button "Weather" "Widget"
  @e3 group "Haidian, Current Location, -7° Celsius, Cloudy, ..."

> phonedriver tap '@e1'
ok tapped @e1 "Weather" · new screen
app com.apple.weather (Weather)
@e57 button "--" "High of , Low of "
@e59 group "Location Chooser" "Haidian, current location, city 1 of 1"

> phonedriver press home
ok pressed home
the screen before the last one is back, except:
+ @e65 text "22:58"
```

## 接入 Trae（MCP）

phonedriver 的 `init` 只认识 Claude Code / Codex / Cursor / VS Code / Gemini CLI，不认 Trae。Trae 支持**项目级**配置：项目根目录 `.trae/mcp.json`，已写入 [.trae/mcp.json](file:///d:/Jackie/Art/Art-of-Algorithm/.trae/mcp.json)：

```json
{
  "mcpServers": {
    "phonedriver": {
      "command": "cmd",
      "args": ["/c", "npx", "-y", "phonedriver", "mcp"]
    }
  }
}
```

Windows 上用 `cmd /c` 包一层，避免 `.ps1`/`.cmd` shim 在不带 shell 的 spawn 下报 ENOENT。保存后重载 Trae 窗口即可加载。

已验证（手工走 MCP stdio 握手）：

```text
INIT OK: {"name":"phonedriver","version":"0.2.1"}
TOOLS: 20 apps, batch, checkpoint, clipboard, devices, launch, logs, network,
       press, replay, screenshot, scroll, set, setting, shell, snapshot,
       swipe, tap, type, wait
```

也可以放在全局：「设置 → MCP → 添加 → 手动添加」，配置内容同上。装了插件（plugin）就不要再加 MCP server，否则工具会重复出现。

## References

* [GitHub: hridaya423/phonedriver](https://github.com/hridaya423/phonedriver)
* [How to control an iPhone from Windows without a Mac](https://phonedriver.dev/docs/iphone-from-windows/)
* [Docs](https://phonedriver.dev/docs/) / [Reference](https://phonedriver.dev/docs/reference/)
