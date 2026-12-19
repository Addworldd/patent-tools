# -*- coding: utf-8 -*-
"""
智慧芽专利中英对照可批注 HTML 生成器 - 主入口 (app.py)

功能升级：
1. 单篇极速生成 + 批量批量导出（支持多行链接粘贴 / 上传 Excel 表格自动提取超链接）；
2. 内置 DeepSeek 大模型高精度专利专业翻译与质量质检门禁；
3. 支持官方高清附图下载内嵌 (路线B) 与滚动条高亮指示滑轨；
4. 支持双模运行：本地 WebUI 控制面板 + 命令行 CLI 批量调用。
"""

import os
import re
import sys
import io
import json
import time
import socket
import asyncio
import base64
import tempfile
import threading
import subprocess
import webbrowser

# 无控制台 (--noconsole) 模式下 stdout/stderr 可能为 None，安全兜底避免 write 报错
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs, unquote

# 资源路径自适应（兼容 PyInstaller 打包环境 sys._MEIPASS）
if getattr(sys, 'frozen', False):
    BASE_DIR = sys._MEIPASS
    APP_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    APP_DIR = BASE_DIR

SCRIPTS_DIR = os.path.join(BASE_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# 打包模式下屏蔽可选依赖 numpy，让 openpyxl 捕获 ImportError 优雅降级（保留瘦身效果且不崩溃）
if getattr(sys, 'frozen', False):
    sys.modules['numpy'] = None

import openpyxl
from fetch_share import fetch_patent_from_share_url, export_as_markdown, export_as_data_json, verify_and_heal_description
from deepseek_translator import DeepSeekTranslator, translate_patent_data_sync, load_config, save_config
from batch_parser import parse_excel_file, parse_text_links


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class GlobalState:
    def __init__(self):
        self.lock = threading.Lock()
        self.mode = "single"  # single or batch
        self.status = "idle"  # idle, running, completed, failed
        self.progress = 0
        self.stage = ""
        self.logs = []
        self.final_html = ""
        self.error = None
        
        # 批量任务状态
        self.batch_tasks = []
        self.batch_total = 0
        self.batch_completed = 0
        self.batch_current_idx = 0

    def reset_single(self):
        with self.lock:
            self.mode = "single"
            self.status = "running"
            self.progress = 5
            self.stage = "正在准备启动浏览器引擎..."
            self.logs = []
            self.final_html = ""
            self.error = None

    def reset_batch(self, tasks):
        with self.lock:
            self.mode = "batch"
            self.status = "running"
            self.progress = 0
            self.stage = f"正在启动批量导出任务（共 {len(tasks)} 件）..."
            self.logs = []
            self.batch_tasks = tasks
            self.batch_total = len(tasks)
            self.batch_completed = 0
            self.batch_current_idx = 0
            self.final_html = ""
            self.error = None

    def add_log(self, text):
        with self.lock:
            clean = text.strip()
            if not clean:
                return
            self.logs.append(clean)
            if self.mode == "single":
                if "访问摘要页" in clean:
                    self.progress = 15
                    self.stage = "1/4: 访问摘要页建立鉴权会话并提取著录项..."
                elif "访问权利要求页" in clean:
                    self.progress = 30
                    self.stage = "2/4: 访问权利要求页提取原文及权项..."
                elif "访问说明书页" in clean:
                    self.progress = 45
                    self.stage = "3/4: 访问说明书页提取原文段落及段号..."
                elif "DeepSeek" in clean and "启动" in clean:
                    self.progress = 60
                    self.stage = "4/4: 正在调用 DeepSeek 进行大模型高精专利翻译..."
                elif "HTML 单文件生成完成" in clean:
                    self.progress = 100
                    self.stage = "全部完成！"

    def update_single_progress(self, current, total, item_type="项"):
        with self.lock:
            if self.mode == "single":
                ratio = current / max(1, total)
                self.progress = int(60 + ratio * 30)
                self.stage = f"正在进行 DeepSeek 专利翻译: {current}/{total} {item_type}..."

    def update_batch_task(self, idx, status, html_path="", error=""):
        with self.lock:
            if 0 <= idx < len(self.batch_tasks):
                self.batch_tasks[idx]["status"] = status
                if html_path:
                    self.batch_tasks[idx]["html"] = html_path
                if error:
                    self.batch_tasks[idx]["error"] = str(error)
                if status in ["completed", "failed"]:
                    self.batch_completed += 1
                ratio = self.batch_completed / max(1, self.batch_total)
                self.progress = int(ratio * 100)
                self.stage = f"批量进度: {self.batch_completed}/{self.batch_total} 件已完成 ({self.progress}%)"

    def get_state(self, since=0):
        with self.lock:
            return {
                "mode": self.mode,
                "status": self.status,
                "progress": self.progress,
                "stage": self.stage,
                "logs": self.logs[since:],
                "final_html": self.final_html,
                "error": self.error,
                "batch_tasks": self.batch_tasks,
                "batch_total": self.batch_total,
                "batch_completed": self.batch_completed,
                "batch_current_idx": self.batch_current_idx
            }

    def complete(self, final_html=""):
        with self.lock:
            self.status = "completed"
            self.progress = 100
            self.stage = "全部任务生成完成！"
            self.final_html = final_html

    def fail(self, err_msg):
        with self.lock:
            self.status = "failed"
            self.error = str(err_msg)


STATE = GlobalState()
HEARTBEAT = {
    "connected": False,
    "last_seen": 0.0,
    "shutdown_at": 0.0,
}


def resolve_output_dir(out_dir=None):
    """解析输出目录：优先传入参数，其次读取上次记忆路径。"""
    candidate = (out_dir or "").strip()
    if not candidate:
        cfg = load_config()
        candidate = (cfg.get("output_dir") or "").strip()
    if not candidate:
        raise ValueError("请先选择输出目录。")
    os.makedirs(candidate, exist_ok=True)
    cfg = load_config()
    if cfg.get("output_dir") != candidate:
        cfg["output_dir"] = candidate
        save_config(cfg)
    return candidate


def process_single_patent(url, api_key=None, out_dir=None, with_figures=True, target_lang=None, extra_prompt=None, log_cb=None, prog_cb=None):
    """单篇专利全流程处理：抓取 -> (有sk禁用机翻并走DeepSeek严格翻译 / 无sk走智慧芽机翻) -> 导出 MD -> 导出 Data.json -> 渲染 HTML"""
    output_dir = resolve_output_dir(out_dir)

    orig_stdout = sys.stdout
    def log(msg):
        if log_cb:
            log_cb(msg)
        elif orig_stdout is not None:
            try:
                orig_stdout.write(str(msg) + "\n")
                orig_stdout.flush()
            except Exception:
                pass

    log(f"[*] 开始处理: {url[:70]}...")
    log(f"[*] 输出目录: {output_dir}")

    # 预先判断是否配置了 DeepSeek API Key (sk)
    translator = DeepSeekTranslator(api_key=api_key, target_lang=target_lang, extra_prompt=extra_prompt)
    has_sk = translator.is_configured()
    # 配置了 sk 时，不使用或回退智慧芽机翻
    fetch_trans_mode = 'empty' if has_sk else 'patsnap'
    log(f"[*] 翻译方式: {'DeepSeek 大模型翻译' if has_sk else '智慧芽机翻'}")

    # 1. 抓取专利原文与元数据
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    class LogCapturer:
        def write(self, s):
            if s.strip():
                log(s.strip())
        def flush(self): pass

    old_stdout = sys.stdout
    sys.stdout = LogCapturer()
    try:
        patent_data = loop.run_until_complete(fetch_patent_from_share_url(
            url, 
            headless=True,
            trans_mode=fetch_trans_mode,
            with_figures=with_figures
        ))
    finally:
        sys.stdout = old_stdout
        loop.close()

    bib = patent_data.get('biblio', {})
    pn = bib.get('pn') or 'PATENT'
    title = bib.get('title') or ''
    lang_suffix = patent_data.get('lang_suffix') or ('中文批注' if not patent_data.get('is_foreign', True) else '中外对照')

    # 2. 若已配置 sk 且为外文专利，强制执行 DeepSeek 严格翻译（禁止回退机翻）
    if has_sk and patent_data.get('is_foreign', True):
        extra_hint = f" (含附加提示词: {len(translator.extra_prompt)} 字)" if translator.extra_prompt else ""
        log(f"[+] [{pn}] 启动 DeepSeek 严格专利翻译 (目标语言: {translator.target_lang}{extra_hint})...")
        def on_prog(cur, tot, itype):
            if prog_cb:
                prog_cb(cur, tot, itype)
        try:
            patent_data = translate_patent_data_sync(
                patent_data,
                api_key=api_key,
                progress_callback=on_prog,
                target_lang=translator.target_lang,
                extra_prompt=translator.extra_prompt
            )
        except Exception as e_tr:
            raise RuntimeError(f"[{pn}] DeepSeek 翻译失败（已配置 sk，禁止回退智慧芽机翻）: {e_tr}")

        qual = patent_data.get("translation_quality", {})
        log(f"[✔] [{pn}] 翻译门禁质检报告: 权项覆盖率 {qual.get('claim_coverage', '-')}, 说明书覆盖率 {qual.get('desc_coverage', '-')}")
        if not qual.get("is_all_clean", False):
            miss_c = qual.get("missing_claims", [])
            miss_p = qual.get("missing_paras", [])
            raise RuntimeError(
                f"[{pn}] DeepSeek 翻译未全部完成（已配置 sk，禁止回退智慧芽机翻）！"
                f"未译权项: {miss_c or '无'}，未译段落数: {len(miss_p)}。"
            )
        from fetch_share import extract_reference_numerals
        patent_data['glossary'] = extract_reference_numerals(patent_data.get('claims', []), patent_data.get('description', []))

    # 2.2 说明书段号一致性校验与门禁自检（Gatekeeper）
    desc_list = patent_data.get('description', [])
    if desc_list:
        healed_desc, heal_report = verify_and_heal_description(desc_list, patent_id=pn)
        patent_data['description'] = healed_desc
        patent_data['continuity'] = heal_report
        log(f"[✔] [{pn}] 智慧芽段号门禁质检: 范围={heal_report.get('range')}, 总段数={heal_report.get('count')}, 缺口={heal_report.get('gaps') or '无'}")
        if heal_report.get('actions'):
            for act in heal_report['actions']:
                log(f"    -> 说明书段号纠偏: {act}")

    inter_dir = os.path.join(output_dir, "_intermediates")
    os.makedirs(inter_dir, exist_ok=True)

    # 2.5 导出原始抓取 JSON (存入 _intermediates 子目录)
    raw_path = os.path.join(inter_dir, f"{pn}_patsnap_raw.json")
    with open(raw_path, "w", encoding="utf-8") as f:
        json.dump(patent_data, f, ensure_ascii=False, indent=2)

    # 3. 导出 Markdown (按实际语种动态命名，存入 _intermediates 子目录)
    md_path = os.path.join(inter_dir, f"{pn}_全文_{lang_suffix}.md")
    export_as_markdown(patent_data, md_path)
    log(f"[+] [{pn}] Markdown 已生成: {md_path}")

    # 4. 导出 data.json (存入 _intermediates 子目录)
    data_path = os.path.join(inter_dir, f"{pn}_data.json")
    export_as_data_json(patent_data, data_path)

    # 5. 生成统一单文件 HTML（按实际语种动态命名，取消本机版/可迁移版双轨后缀）
    html_path = os.path.join(output_dir, f"{pn}_{lang_suffix}.html")
    tpl_path = os.path.join(BASE_DIR, "templates", "page_local.html")
    if not os.path.exists(tpl_path):
        raise FileNotFoundError(f"找不到 HTML 模板: {tpl_path}")

    with open(tpl_path, "r", encoding="utf-8") as f:
        tpl = f.read()

    with open(data_path, "r", encoding="utf-8") as f:
        data_obj = json.load(f)

    # 安全清洗 data_obj 中所有字符串的非法控制字符（除 \n, \t 外的 ASCII < 32），杜绝 JSON 解析报错
    def sanitize_obj(obj):
        if isinstance(obj, str):
            return "".join(c for c in obj if c in ('\n', '\t') or ord(c) >= 32)
        elif isinstance(obj, list):
            return [sanitize_obj(x) for x in obj]
        elif isinstance(obj, dict):
            return {k: sanitize_obj(v) for k, v in obj.items()}
        return obj

    data_obj = sanitize_obj(data_obj)
    data_js = json.dumps(data_obj, ensure_ascii=False, indent=1).replace("</", "<\\/")

    def h(s):
        return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    full_title = f"{pn} - {title}" if title else pn
    full_sub = data_obj.get("subtitle", "")
    if full_sub:
        full_sub = re.sub(r'[\r\n]+', '、', full_sub).strip('、 ')
    html = (tpl
            .replace("__TITLE__", h(full_title))
            .replace("__SUBTITLE__", h(full_sub))
            .replace("__DATA__", data_js)
            .replace("__DOC_ID__", json.dumps(pn, ensure_ascii=False))
            .replace("__INLINED_MARKS_JSON__", "[]"))

    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    html_size_kb = round(os.path.getsize(html_path) / 1024, 1)
    log(f"[✔] [{pn}] HTML 单文件生成完成: {html_path} ({html_size_kb} KB)")

    if sys.platform == 'win32' and not log_cb:
        try:
            subprocess.Popen(f'explorer.exe /select,"{os.path.abspath(html_path)}"', shell=True)
        except Exception:
            pass

    return {
        "ok": True,
        "pn": pn,
        "title": title,
        "lang_suffix": lang_suffix,
        "html_path": html_path,
        "size_kb": html_size_kb
    }


def run_single_pipeline_worker(url, api_key=None, out_dir=None, with_figures=True, target_lang=None, extra_prompt=None):
    """单篇后台任务执行器"""
    try:
        STATE.reset_single()
        res = process_single_patent(
            url,
            api_key=api_key,
            out_dir=out_dir,
            with_figures=with_figures,
            target_lang=target_lang,
            extra_prompt=extra_prompt,
            log_cb=STATE.add_log,
            prog_cb=STATE.update_single_progress
        )
        STATE.complete(res["html_path"])
    except Exception as e:
        STATE.fail(str(e))
        STATE.add_log(f"[!] 处理异常: {e}")


def run_batch_pipeline_worker(tasks, api_key=None, out_dir=None, with_figures=True, target_lang=None, extra_prompt=None, max_workers=3):
    """批量后台任务执行器（支持多篇并发，默认同时处理 3 篇）"""
    import concurrent.futures
    try:
        STATE.reset_batch(tasks)
        total = len(tasks)
        workers = max(1, min(int(max_workers or 3), total))
        STATE.add_log(f"============================================================")
        STATE.add_log(f"[*] 开始批量并发流水线：共 {total} 件，并发数 {workers}，目标语言：{target_lang or '中文'}")
        STATE.add_log(f"============================================================")

        def _process_one(i, item):
            url = item.get("url", "").strip()
            pn_hint = item.get("pn", f"#{i+1}")
            if not url:
                STATE.update_batch_task(i, "failed", error="URL 为空")
                return
            STATE.update_batch_task(i, "running")
            STATE.add_log(f"\n---> [{i+1}/{total}] 启动处理: {pn_hint}...")
            try:
                res = process_single_patent(
                    url,
                    api_key=api_key,
                    out_dir=out_dir,
                    with_figures=with_figures,
                    target_lang=target_lang,
                    extra_prompt=extra_prompt,
                    log_cb=STATE.add_log,
                    prog_cb=None
                )
                STATE.update_batch_task(i, "completed", html_path=res["html_path"])
                STATE.add_log(f"[✔] [{i+1}/{total}] {res['pn']} 成功完成！")
            except Exception as e:
                STATE.update_batch_task(i, "failed", error=str(e))
                STATE.add_log(f"[!] [{i+1}/{total}] {pn_hint} 处理失败: {e}")

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_process_one, i, item) for i, item in enumerate(tasks)]
            concurrent.futures.wait(futs)

        STATE.complete()
        STATE.add_log(f"\n============================================================")
        STATE.add_log(f"🎉 批量任务全部处理完毕！共处理 {total} 件，详情见下方清单。")
        STATE.add_log(f"============================================================")

    except Exception as e:
        STATE.fail(str(e))
        STATE.add_log(f"[!] 批量任务异常中断: {e}")


class RequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            html_file = os.path.join(BASE_DIR, "web", "index.html")
            if os.path.exists(html_file):
                with open(html_file, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(content)
            else:
                self.send_error(404, "web/index.html not found")
        elif path == "/api/config":
            cfg = load_config()
            safe_cfg = cfg.copy()
            k = safe_cfg.get("api_key", "")
            if k and len(k) > 10:
                safe_cfg["api_key_masked"] = k[:6] + "..." + k[-4:]
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps(safe_cfg).encode("utf-8"))
        elif path == "/api/status":
            qs = parse_qs(parsed.query)
            since = int(qs.get("since", [0])[0])
            state = STATE.get_state(since=since)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps(state).encode("utf-8"))
        elif path == "/api/open":
            qs = parse_qs(parsed.query)
            target = unquote(qs.get("target", [""])[0])
            ok = False
            err = ""
            if target and os.path.exists(target):
                abs_t = os.path.normpath(os.path.abspath(target))
                try:
                    if sys.platform == 'win32':
                        os.startfile(abs_t)
                    else:
                        webbrowser.open("file://" + abs_t)
                    ok = True
                except Exception as e:
                    err = str(e)
            else:
                err = f"文件不存在: {target}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": ok, "error": err}, ensure_ascii=False).encode("utf-8"))
        elif path == "/api/open-folder":
            qs = parse_qs(parsed.query)
            target = unquote(qs.get("target", [""])[0])
            cfg = load_config()
            saved_dir = (cfg.get("output_dir") or "").strip()
            out_path = target if (target and os.path.exists(target)) else saved_dir
            ok = False
            err = ""
            if out_path and sys.platform == 'win32':
                abs_p = os.path.normpath(os.path.abspath(out_path))
                try:
                    if os.path.isfile(abs_p):
                        subprocess.Popen(['explorer.exe', f'/select,{abs_p}'])
                    else:
                        os.makedirs(abs_p, exist_ok=True)
                        os.startfile(abs_p)
                    ok = True
                except Exception as e:
                    err = str(e)
            else:
                err = f"路径不存在: {out_path}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": ok, "error": err}, ensure_ascii=False).encode("utf-8"))
        else:
            self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length) if length > 0 else b'{}'
        try:
            data = json.loads(body.decode('utf-8'))
        except Exception:
            data = {}

        if path == "/api/config":
            new_key = data.get("api_key", None)
            new_lang = data.get("target_lang", "").strip()
            new_prompt = data.get("extra_prompt", None)
            new_out_dir = data.get("output_dir", None)
            cfg = load_config()
            if new_key is not None:
                cfg["api_key"] = new_key.strip()
            if new_lang:
                cfg["target_lang"] = new_lang
            if new_prompt is not None:
                cfg["extra_prompt"] = new_prompt.strip()
            if new_out_dir is not None:
                cfg["output_dir"] = new_out_dir.strip()
            save_config(cfg)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        elif path == "/api/pick-folder":
            selected = ""
            if sys.platform == 'win32':
                cfg = load_config()
                init_dir = (cfg.get("output_dir") or "").replace("'", "''")
                ps_script = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$owner = New-Object System.Windows.Forms.Form; "
                    "$owner.TopMost = $true; $owner.StartPosition = 'CenterScreen'; "
                    "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                    "$f.Description = '请选择输出目录'; "
                    "$f.ShowNewFolderButton = $true; "
                    + (f"if (Test-Path -LiteralPath '{init_dir}') {{ $f.SelectedPath = '{init_dir}' }}; " if init_dir else "")
                    + "if ($f.ShowDialog($owner) -eq 'OK') { [Console]::Write($f.SelectedPath) }; "
                    "$owner.Dispose()"
                )
                try:
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = 0
                    proc = subprocess.run(
                        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                        capture_output=True, text=True, timeout=120,
                        startupinfo=si,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                    )
                    selected = (proc.stdout or "").strip()
                except Exception:
                    selected = ""
            if selected:
                cfg = load_config()
                cfg["output_dir"] = selected
                save_config(cfg)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": bool(selected), "output_dir": selected}, ensure_ascii=False).encode("utf-8"))

        elif path == "/api/test-deepseek":
            req_key = data.get("api_key", "").strip() or None
            translator = DeepSeekTranslator(api_key=req_key)
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                res = loop.run_until_complete(translator.test_connection())
            finally:
                loop.close()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps(res, ensure_ascii=False).encode("utf-8"))

        elif path == "/api/heartbeat":
            HEARTBEAT["connected"] = True
            HEARTBEAT["last_seen"] = time.time()
            HEARTBEAT["shutdown_at"] = 0.0
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        elif path == "/api/shutdown":
            # 留出 2.5 秒缓冲，区分“刷新页面”与“真正关闭标签页”
            if HEARTBEAT["connected"]:
                HEARTBEAT["shutdown_at"] = time.time() + 2.5
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        elif path == "/api/start":
            url = data.get("url", "").strip()
            api_key = data.get("api_key", "").strip() or None
            out_dir = data.get("output_dir", "").strip() or None
            with_figures = bool(data.get("with_figures", True))
            target_lang = data.get("target_lang", "中文").strip() or "中文"
            extra_prompt = data.get("extra_prompt", "").strip() or None
            if not url:
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "error": "URL 不能为空"}, ensure_ascii=False).encode("utf-8"))
                return
            try:
                out_dir = resolve_output_dir(out_dir)
            except Exception as e_dir:
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "error": str(e_dir)}, ensure_ascii=False).encode("utf-8"))
                return

            t = threading.Thread(target=run_single_pipeline_worker, args=(url, api_key, out_dir, with_figures, target_lang, extra_prompt))
            t.daemon = True
            t.start()

            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        elif path == "/api/parse-batch":
            text = data.get("text", "").strip()
            file_base64 = data.get("file_base64", "")
            filename = data.get("filename", "")

            items = []
            if file_base64:
                try:
                    file_bytes = base64.b64decode(file_base64)
                    suffix = os.path.splitext(filename)[1] or ".xlsx"
                    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                        tmp.write(file_bytes)
                        tmp_path = tmp.name

                    if suffix.lower() in [".xlsx", ".xls"]:
                        items = parse_excel_file(tmp_path)
                    else:
                        txt_content = file_bytes.decode("utf-8", errors="ignore")
                        items = parse_text_links(txt_content)
                    
                    try: os.unlink(tmp_path)
                    except: pass
                except Exception as e:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": False, "error": f"解析文件失败: {str(e)}"}, ensure_ascii=False).encode("utf-8"))
                    return
            elif text:
                items = parse_text_links(text)

            # 结构格式化
            formatted = []
            for i, it in enumerate(items):
                formatted.append({
                    "id": i + 1,
                    "pn": it.get("pn", f"PATENT_{i+1}"),
                    "url": it.get("url", ""),
                    "status": "waiting",
                    "html": "",
                    "error": ""
                })

            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "items": formatted, "count": len(formatted)}, ensure_ascii=False).encode("utf-8"))

        elif path == "/api/start-batch":
            tasks = data.get("tasks", [])
            api_key = data.get("api_key", "").strip() or None
            out_dir = data.get("output_dir", "").strip() or None
            with_figures = bool(data.get("with_figures", True))
            target_lang = data.get("target_lang", "中文").strip() or "中文"
            extra_prompt = data.get("extra_prompt", "").strip() or None
            if not tasks:
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "error": "任务列表不能为空"}, ensure_ascii=False).encode("utf-8"))
                return
            try:
                out_dir = resolve_output_dir(out_dir)
            except Exception as e_dir:
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "error": str(e_dir)}, ensure_ascii=False).encode("utf-8"))
                return

            t = threading.Thread(target=run_batch_pipeline_worker, args=(tasks, api_key, out_dir, with_figures, target_lang, extra_prompt))
            t.daemon = True
            t.start()

            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        else:
            self.send_error(404)

    def log_message(self, format, *args):
        pass


def find_free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(('', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main():
    if len(sys.argv) > 1 and not sys.argv[1].startswith("--gui"):
        import argparse
        parser = argparse.ArgumentParser(description="智慧芽专利中英对照可批注 HTML 生成器")
        parser.add_argument("url", nargs="?", help="智慧芽分享链接 (若指定则执行单篇)")
        parser.add_argument("--batch-file", help="批量链接文本文件 (每行一个 URL)")
        parser.add_argument("--batch-excel", help="批量 Excel 表格路径")
        parser.add_argument("--api-key", help="DeepSeek API Key")
        parser.add_argument("--target-lang", default="中文", help="译文目标语言 (例如: 中文, 英文, 日语, 德语, 韩语 等)")
        parser.add_argument("--with-figures", action=argparse.BooleanOptionalAction, default=True,
                            help="是否拉取官方附图")
        parser.add_argument("--out-dir", default=os.path.join(APP_DIR, "output"), help="输出目录")
        args = parser.parse_args()

        if args.batch_excel:
            items = parse_excel_file(args.batch_excel)
            run_batch_pipeline_worker(items, api_key=args.api_key, out_dir=args.out_dir, with_figures=args.with_figures, target_lang=args.target_lang)
        elif args.batch_file:
            with open(args.batch_file, "r", encoding="utf-8") as f:
                items = parse_text_links(f.read())
            run_batch_pipeline_worker(items, api_key=args.api_key, out_dir=args.out_dir, with_figures=args.with_figures, target_lang=args.target_lang)
        elif args.url:
            run_single_pipeline_worker(args.url, api_key=args.api_key, out_dir=args.out_dir, with_figures=args.with_figures, target_lang=args.target_lang)
        else:
            parser.print_help()
        return

    # 默认启动 WebUI
    port = find_free_port()
    server = ThreadingHTTPServer(('127.0.0.1', port), RequestHandler)
    url = f"http://127.0.0.1:{port}"

    print("================================================================================")
    print(" 智慧芽专利中英对照生成器 - 支持单篇与批量导出 (内置 DeepSeek 专业专利翻译) ")
    print("================================================================================")
    print(f"[*] 本地 WebUI 控制台运行于: {url}")
    print("[*] 正在启动并打开默认浏览器...")

    threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    # 关闭页面自动退出看门狗：仅在网页主动关闭（/api/shutdown）且无刷新心跳时优雅退出，
    # 避免浏览器对后台标签页定时器节流导致服务被误关
    def watchdog():
        while True:
            time.sleep(1.0)
            if not HEARTBEAT["connected"]:
                continue
            now = time.time()
            is_busy = False
            try:
                st = STATE.get_state()
                is_busy = (st.get("status") == "running")
            except Exception:
                pass
            if is_busy:
                HEARTBEAT["shutdown_at"] = 0.0
                continue
            if HEARTBEAT["shutdown_at"] > 0 and now >= HEARTBEAT["shutdown_at"]:
                server.shutdown()
                break

    t_wd = threading.Thread(target=watchdog, daemon=True)
    t_wd.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
