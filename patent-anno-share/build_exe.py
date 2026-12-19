# -*- coding: utf-8 -*-
"""
PyInstaller 打包脚本 (build_exe.py)

功能：将整个 patent-anno-share 工具打包为独立的 Windows 可执行文件 (.exe)
包含：
  - 核心 Python 代码与脚本库 (scripts/)
  - HTML 渲染模板 (templates/page_local.html)
  - Web 控制面板 (web/index.html)
  - 配置文件 (config.json)
  - Playwright 驱动支持
"""

import os
import sys
import shutil
import subprocess

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ENTRY = os.path.join(BASE_DIR, "app.py")
DIST_DIR = os.path.join(BASE_DIR, "dist")
BUILD_DIR = os.path.join(BASE_DIR, "build")

# 资源数据包含
datas = [
    (os.path.join(BASE_DIR, "templates"), "templates"),
    (os.path.join(BASE_DIR, "web"), "web"),
    (os.path.join(BASE_DIR, "scripts"), "scripts"),
    (os.path.join(BASE_DIR, "config.json"), "."),
]

def build():
    print("================================================================================")
    print("        正在使用 PyInstaller 打包【智慧芽专利中英对照生成器.exe】...          ")
    print("================================================================================")
    
    # 强制执行打包前质量门禁与端到端自动化回归测试
    gatekeeper_script = os.path.join(BASE_DIR, "scripts", "test_gatekeeper.py")
    if os.path.exists(gatekeeper_script):
        print("[*] 正在执行打包前质量门禁自动化回归质检 (Gatekeeper CI)...")
        check_ret = subprocess.run([sys.executable, gatekeeper_script], cwd=BASE_DIR)
        if check_ret.returncode != 0:
            print("\n[❌ 致命拦截] 自动化质量门禁测试未全部通过，已坚决中止打包，防止带病发布！")
            sys.exit(1)
        print("[✔] 质量门禁 100% 验证通过，继续执行二进制封装...\n")
    
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noconsole",
        "--name", "PatentAnnoShare",
        "--onedir",
    ]

    # 添加数据文件
    for src, dst in datas:
        if os.path.exists(src):
            cmd.extend(["--add-data", f"{src};{dst}"])

    # 排除无用大型科学计算/GUI 库，大幅减小打包体积（立减 26MB+）
    for mod in ["numpy", "pandas", "scipy", "matplotlib", "tkinter", "PyQt5", "PyQt6", "PySide6", "IPython", "pytest"]:
        cmd.extend(["--exclude-module", mod])

    # 收集 playwright 驱动
    cmd.extend(["--collect-all", "playwright"])
    cmd.extend(["--collect-all", "httpx"])

    cmd.append(APP_ENTRY)

    print(f"[*] 执行命令: {' '.join(cmd)}")
    ret = subprocess.run(cmd, cwd=BASE_DIR)

    if ret.returncode == 0:
        raw_dir = os.path.join(DIST_DIR, "PatentAnnoShare")
        old_exe = os.path.join(raw_dir, "PatentAnnoShare.exe")
        new_exe = os.path.join(raw_dir, "智慧芽专利中英对照生成器.exe")
        if os.path.exists(old_exe):
            try:
                shutil.copy2(old_exe, new_exe)
            except Exception:
                pass

        # 同步更新 '智慧芽专利中英对照生成器' 目录以确保桌面快捷方式永远指向最新编译版本
        zh_dir = os.path.join(DIST_DIR, "智慧芽专利中英对照生成器")
        try:
            shutil.copytree(raw_dir, zh_dir, dirs_exist_ok=True)
            print(f"[+] 已同步更新桌面快捷方式目标目录: {zh_dir}")
        except Exception as e:
            print(f"[!] 同步更新中文目录时出错: {e}")

        exe_path = os.path.join(raw_dir, "PatentAnnoShare.exe")
        # 打包后真机冒烟自检：启动 2.5 秒确认进程存活无导入/启动异常
        print("[*] 正在执行打包产物真机启动冒烟测试...")
        import time
        smoke_proc = subprocess.Popen(
            [exe_path, "--gui"],
            cwd=raw_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        time.sleep(2.5)
        if smoke_proc.poll() is not None:
            out_b, err_b = smoke_proc.communicate(timeout=3)
            print(f"[❌ 致命拦截] 可执行程序启动失败 (exit={smoke_proc.returncode})!")
            if err_b:
                print(err_b.decode("utf-8", errors="ignore"))
            sys.exit(1)
        smoke_proc.terminate()
        try:
            smoke_proc.wait(timeout=3)
        except Exception:
            smoke_proc.kill()
        print("[✔] 启动冒烟测试通过：进程正常拉起无崩溃！")
        print("\n================================================================================")
        print("                           [+] 打包成功！                                       ")
        print("================================================================================")
        print(f"[*] 可执行程序路径: {exe_path}")
        print("--------------------------------------------------------------------------------")
        print("【使用方式】:")
        print("  1. 双击 PatentAnnoShare.exe 或 智慧芽专利中英对照生成器.exe 即可打开控制台；")
        print("  2. 在界面中输入分享链接与 DeepSeek API Key，即可一键生成中英对照 HTML；")
        print("  3. 也可在命令行运行：PatentAnnoShare.exe \"<链接>\"")
        print("================================================================================")
    else:
        print("\n[!] 打包失败，请检查上方 PyInstaller 报错信息。")


if __name__ == "__main__":
    build()
