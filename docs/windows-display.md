# Windows 窗口不显示 / Missing windows on Windows

## INFOZ 固件中控的多点触控

在 Windows 的“固件中控”窗口里直接触摸画面。2026.44.25 Cybertruck
使用 Xvfb 时可接收最多 10 个同时按下的触点。用两指在车模上分开或合拢可测试缩放。
网页能否缩放或旋转取决于网页自身的手势设置。触控板和鼠标仍可点击、拖动和滚动。

触点必须从画面内开始。窗口失去焦点或重新连接时，进行中的手势会取消。
如遇启动后仍只能单指操作，确认固件会话和中控窗口都已加载更新。
在 Lab 会话的 `center.log` 中查找 `Lab touchscreen attached`。
双指操作时应能看到两个不同的 `TouchEvent` 编号。

## INFOZ touchscreen input

The Windows Firmware Center viewer accepts up to ten simultaneous contacts
on the 2026.44.25 Cybertruck Xvfb profile. Spread or pinch two fingers over
the vehicle visualization to test zoom. Chromium pages handle gestures
according to their own touch policies. The mouse and touchpad retain their
pointer and scroll controls. Start gestures inside the image. Switching away
or disconnecting cancels active touches.

## 中文

Windows 原生控制面板与 WSL 中的固件窗口使用不同的显示链路。控制面板能打开，并不代表中控和仪表窗口也能显示。首次启动时，控制面板会放到 Qt 主屏幕的可用区域内；再次打开已有面板会保留手动移动的位置。

先在 PowerShell 查看 WSL 版本和 Debian 所用的模式：

```powershell
wsl --version
wsl --list --verbose
```

Debian 应使用 WSL 2。检查 `%UserProfile%\.wslconfig`，如果已有 `[wsl2]` 下的 `guiApplications=false`，改为 `true`；没有这项则保持默认即可。

在 Debian 终端运行一个独立窗口。如果尚未安装工具，先安装：

```bash
sudo apt update
sudo apt install x11-apps x11-utils
xdpyinfo
xclock
```

`xdpyinfo` 成功只说明 X11 服务器接受连接，还需要亲眼确认 `xclock` 出现在 Windows 桌面。若它也不显示，先处理 WSLg，再启动固件。移动控制面板无法修复这一层。

保存其他 WSL 工作后，在管理员 PowerShell 更新并重启 WSL。`wsl --shutdown` 会停止所有 WSL 发行版和其中的程序：

```powershell
wsl --update
wsl --shutdown
```

重新打开 Debian，再试 `xclock`。仍无窗口时，检查 shell 启动文件有没有覆盖 WSL 自动设置的 `DISPLAY`，并保留下面的信息用于排查；不要先把 `DISPLAY` 改成 Windows 主机 IP。

```bash
printenv DISPLAY WAYLAND_DISPLAY XDG_RUNTIME_DIR
ls -ld /tmp/.X11-unix /mnt/wslg/.X11-unix
ls -l /tmp/.X11-unix/X0
tail -n 100 /mnt/wslg/weston.log
```

记录 `xclock` 的终端报错、WSL 版本，以及 Windows 显卡型号和驱动版本。如果 `xclock` 可见而固件窗口不可见，再检查应用的启动日志和会话日志。

## English

The native Windows control panel and the firmware windows use separate display paths. Opening the panel does not establish that WSLg can display Center or Cluster. A new panel is placed in the Qt primary screen's work area; reopening an existing panel preserves its position.

In PowerShell, run `wsl --version` and `wsl --list --verbose`. Debian must use WSL 2. If `%UserProfile%\.wslconfig` sets `guiApplications=false` under `[wsl2]`, change it to `true`; otherwise leave the default.

In Debian, install `x11-apps` and `x11-utils` if needed, then run `xdpyinfo` and `xclock` using the commands above. A successful X11 connection does not prove that a window reached the Windows desktop. Confirm that the clock is actually visible before starting firmware.

If the clock is missing, save work in every WSL distribution, then run `wsl --update` and `wsl --shutdown` in administrator PowerShell. Shutdown stops all WSL distributions and their programs. Reopen Debian and try the clock again.

If it still fails, check for shell startup overrides of `DISPLAY`. Collect the environment, socket information and Weston log with the commands above, along with any `xclock` error, WSL version and Windows GPU driver version. Keep WSL's automatic display settings rather than replacing them with a Windows host IP. If the clock works, continue with the app's launcher and session logs.

References: [Microsoft WSL GUI setup](https://learn.microsoft.com/en-us/windows/wsl/tutorials/gui-apps), [WSL configuration](https://learn.microsoft.com/en-us/windows/wsl/wsl-config), [WSLg diagnostics](https://github.com/microsoft/wslg/wiki).
