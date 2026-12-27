@echo off
chcp 65001 >nul
title 开启每日抽奖 token
if exist "%~dp0auto_draw.py" (
    cd /d "%~dp0"
) else (
    cd /d "E:\MyCode\baiyeqiandao\baiyeqiandao"
)
echo.
echo ============================================
echo   白夜电竞每日抽奖 - 一键开启 token
echo ============================================
echo   请保持电脑版微信已登录，稍后点一次抽奖链接即可
echo   本窗口会自动抓取并验证，成功后可关闭
echo ============================================
echo.
"C:\Users\35294\AppData\Local\Programs\Python\Python312\python.exe" auto_draw.py refresh
echo.
pause
