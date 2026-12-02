@echo off
chcp 65001 >nul
echo ========================================
echo   视频码率检查器 - 构建脚本
echo ========================================
echo.

:: 检查 Python 是否存在
python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未找到 Python，请先安装 Python 3.10+
    pause
    exit /b 1
)

:: 检查 Python 版本 —— 真的比版本, 不是只看有没有 python。
:: 源码用了 PEP 604 的联合类型注解（X 或 None 那种写法）, 实际需要 3.10+。
:: 版本比较里的大于等于号写在双引号里, cmd 不会把它当重定向符。
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [错误] 需要 Python 3.10 或更高版本
    echo     当前版本:
    python --version 2>&1
    pause
    exit /b 1
)

:: 检查 ffprobe
echo [1/4] 检查 ffprobe...
if not exist ffprobe mkdir ffprobe
if not exist ffprobe\ffprobe.exe (
    echo     ffprobe 未找到，正在下载 FFmpeg...
    :: 下载 FFmpeg（包含所有 DLL）
    curl -L -o ffmpeg.zip "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
    powershell -Command "Expand-Archive -Path ffmpeg.zip -DestinationPath . -Force"
    :: 复制 ffprobe.exe 和所有 DLL
    for /r "ffmpeg-master-latest-win64-gpl\bin" %%i in (*.*) do (
        copy "%%i" ffprobe\ >nul
    )
    :: 清理
    rmdir /s /q ffmpeg-master-latest-win64-gpl 2>nul
    del ffmpeg.zip 2>nul
    if not exist ffprobe\ffprobe.exe (
        echo [错误] FFmpeg 下载失败，请手动下载并放入 ffprobe\ffprobe.exe
        echo     下载地址: https://ffmpeg.org/download.html
        pause
        exit /b 1
    )
    echo     FFmpeg 下载完成
)

:: ---- 检查打包进去的 ffmpeg 有没有硬件解码 (2026-11-28) ----
:: 定点截图的「使用 GPU 加速」靠 ffmpeg 的 -hwaccel 实现。d3d11va 在
:: FFmpeg 的 configure 里是 [autodetect] (默认开), 依赖只有 Windows SDK
:: 的头文件 —— BtbN 用 mingw-w64 编译, 所以**正常情况下一定带**。
:: 但这个 ffprobe/ 目录是**下载物**, 可能来自很久以前的构建 —— 所以这里
:: 实测一下, 有问题当场提示, 免得等到跑起来才发现 GPU 走不通。
::
:: ⚠️ **只查 -hwaccels, 不要查 -hwdecoders** —— 后者这个选项在 FFmpeg 里
::    **根本不存在** (源码 fftools/ffmpeg_opt.c 里只有 hwaccels),
::    查它只会得到一句 "Unrecognized option"。
::
:: ⚠️ 只有「存在但太旧/被换过」的情况才需要删掉 ffprobe\ 重新构建 ——
::    绝大多数情况不用管这一步。
echo.
echo     检查硬件解码支持...
for /f "tokens=*" %%a in ('ffprobe\ffmpeg.exe -hide_banner -hwaccels 2^>nul') do (
    echo %%a
)
echo     上面若列出 d3d11va 等, 说明「使用 GPU 加速」可用
echo.

:: 安装依赖
echo [2/4] 安装依赖...
REM 「人物海报」功能需要 OpenCV (2026-12-02):
REM   · 必须是 **contrib** 版 —— 主包没有 TrackerKCF (跟踪「出现时间长」用)
REM   · 必须 **<5** —— OpenCV 5.1.0 删掉了 CascadeClassifier 和内置 Haar xml
REM   · 装不上也不该让构建失败 —— 「人物海报」会提示缺 OpenCV, 其余功能照常
pip install PySide6 pyinstaller -q
if errorlevel 1 (
    echo [错误] 依赖安装失败
    pause
    exit /b 1
)
pip install "opencv-contrib-python-headless>=4.8,<5" -q
if errorlevel 1 (
    echo [警告] OpenCV 安装失败 —— 「人物海报」功能将不可用
    echo        其余功能不受影响。
    echo.
)

:: 检查 YuNet 模型 (人物海报用)
if not exist models\face_detection_yunet_2023mar.onnx (
    echo [警告] 缺少 models\face_detection_yunet_2023mar.onnx
    echo        「人物海报」功能将不可用。
    echo        请从 https://github.com/opencv/opencv_zoo 下载后放到 models\ 目录。
    echo.
)

:: 清理旧构建
echo [3/4] 清理旧构建文件...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

:: 执行构建
echo [4/4] 开始构建...
pyinstaller video_checker.spec
if errorlevel 1 (
    echo [错误] 构建失败
    pause
    exit /b 1
)

echo.
echo ========================================
echo   构建完成！
echo   可执行文件位于: dist\视频码率检查器.exe
echo ========================================
pause
