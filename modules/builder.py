# -*- coding: utf-8 -*-
"""Nuitka 构建命令的构造与执行

- build_command(cfg): 根据配置字典生成 Nuitka 命令行参数列表
- run_build(cfg, log_queue, stop_event): 在线程中执行打包, 逐行输出日志
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading

_VERSION_RE = re.compile(r"[vV]?\s*(\d+(?:\.\d+)*)")

# extra_args 黑名单: UI 已有对应表单控件、不允许被高级参数覆盖的 flag
# Nuitka 对重复 flag 取最后一个, extra_args 在命令行末尾会覆盖 builder 构造的值
# 过滤规则: 以 --foo 开头的都拦截 (--foo=bar 和 --foo bar 两种形式)
_EXTRA_ARGS_BLOCKLIST = frozenset([
    # 输出与模式 (L127-138)
    "--standalone", "--onefile", "--module",
    "--output-dir", "--output-filename",
    # 控制台 (L139-144)
    "--enable-console", "--windows-console-mode",
    # 图标 (L147-152)
    "--windows-icon-from-ico",
    # 插件 (L154-155)
    "--enable-plugin", "--disable-plugin",
    # LTO / jobs / 自动下载 / 清理 (L157-173)
    "--lto", "--jobs", "--assume-yes-for-downloads", "--remove-output",
    # 数据包含 (L175-178) — 防止绕过 UI 直接包含敏感系统目录
    "--include-data-dir", "--include-data-files",
    # 模块包含/排除 (L179-184)
    "--include-package", "--include-module", "--nofollow-import-to",
    # Windows 元数据 (L185-201)
    "--company-name", "--product-name",
    "--file-version", "--product-version",
    "--file-description", "--copyright",
])

# 可运行 `python -m nuitka` 的解释器路径(解析后缓存)
_PYTHON_EXE = None

# 用户在本工具「解释器」页手选的解释器 (完整路径); None = 自动探测
_PYTHON_OVERRIDE = None


def set_python_override(path):
    """设置手选解释器; 传 None 恢复自动探测。"""
    global _PYTHON_OVERRIDE, _PYTHON_EXE
    _PYTHON_OVERRIDE = os.path.normpath(path) if path else None
    _PYTHON_EXE = None  # 作废缓存, 下次按新设置重新探测


# 当前仍在跑的 Nuitka 子进程 (GUI 退出时需硬杀进程树)
_ACTIVE_PROCS = []
_ACTIVE_LOCK = threading.Lock()


def _register_proc(proc):
    with _ACTIVE_LOCK:
        _ACTIVE_PROCS.append(proc)


def _unregister_proc(proc):
    with _ACTIVE_LOCK:
        try:
            _ACTIVE_PROCS.remove(proc)
        except ValueError:
            pass


def stop_active_builds(stop_event=None):
    """通知取消并杀掉仍在运行的 Nuitka 进程树。可从 GUI 线程在退出时调用。"""
    if stop_event is not None:
        stop_event.set()
    with _ACTIVE_LOCK:
        procs = list(_ACTIVE_PROCS)
    for proc in procs:
        if proc.poll() is None:
            _kill_process_tree(proc)


def _is_onefile_temp(path):
    """Nuitka onefile 解包临时目录特征: 在系统临时目录下且路径含 onefile_"""
    if not path:
        return False
    p = os.path.normcase(os.path.abspath(path))
    if "onefile_" in p:
        return True
    tmp = os.path.normcase(tempfile.gettempdir())
    return p.startswith(tmp) and "nuitka" in p


def _probe_nuitka(python):
    """探测指定解释器是否安装了 Nuitka"""
    try:
        proc = subprocess.run(
            [python, "-c",
             "import importlib.metadata as m;print(m.version('nuitka'))"],
            capture_output=True, text=True, timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def _python_candidates():
    """按优先级返回候选解释器路径(去重)"""
    cands = []
    exe = sys.executable
    if exe and os.path.isfile(exe) and not _is_onefile_temp(exe):
        cands.append(exe)
    if os.name == "nt":
        for name in ("python", "python3", "py"):
            p = shutil.which(name)
            if p and p not in cands:
                cands.append(p)
        local = os.environ.get("LOCALAPPDATA")
        if local:
            base = os.path.join(local, "Programs", "Python")
            try:
                for d in sorted(os.listdir(base), reverse=True):
                    p = os.path.join(base, d, "python.exe")
                    if p not in cands and os.path.isfile(p):
                        cands.append(p)
            except OSError:
                pass
    else:
        # Linux / macOS: 常见路径 + PATH
        for name in ("python3", "python", "python3.13", "python3.12", "python3.11"):
            p = shutil.which(name)
            if p and p not in cands:
                cands.append(p)
        for base in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
            for name in ("python3", "python"):
                p = os.path.join(base, name)
                if p not in cands and os.path.isfile(p):
                    cands.append(p)
    return cands


def resolve_python():
    """返回可运行 `python -m nuitka` 的真实解释器路径, 找不到返回 None。

    源码运行: sys.executable 即真实解释器, 直接用。
    编译产物运行: sys.executable 指向 onefile 解包临时目录(已失效),
    回退搜索 PATH 与常见安装位置的 Python, 并探测其已安装 Nuitka。
    结果缓存, 避免每次打包都探测。
    """
    global _PYTHON_EXE
    # 手选优先: 直接用完整路径, 不管它装在什么位置
    if _PYTHON_OVERRIDE:
        return _PYTHON_OVERRIDE
    if _PYTHON_EXE:
        return _PYTHON_EXE
    for cand in _python_candidates():
        if _probe_nuitka(cand):
            _PYTHON_EXE = cand
            return cand
    return None


def _sanitize_version(value):
    """清洗 Windows 版本号: 自动去掉 V/v 前缀, 只保留数字点分; 非法返回空串。"""
    value = (value or "").strip()
    if not value:
        return ""
    m = _VERSION_RE.match(value)
    return m.group(1) if m else ""


def _split_extra(text):
    """将附加参数文本拆分为参数列表(兼容 Windows 命令行)"""
    text = (text or "").strip()
    if not text:
        return []
    try:
        return shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        return text.split()


def _filter_extra_args(args):
    """从 extra_args 里剔除 UI 已管控的 flag, 防止覆盖 UI 构造的命令行。

    支持两种 Nuitka flag 形式:
      1) --flag=value     单参数 (flag 和 value 在同一个 str 里)
      2) --flag value     双参数 (flag 单独一个 str, value 在下一个)

    返回: (filtered_args, blocked_flags) — 保留的参数列表 + 被拦截的 flag 名列表
    """
    if not args:
        return [], []
    filtered = []
    blocked = []
    i = 0
    while i < len(args):
        arg = args[i]
        # 提取 flag 名: 去 -- 前缀, 取 = 前的部分
        if arg.startswith("--"):
            flag_name = arg.split("=", 1)[0]
            if flag_name in _EXTRA_ARGS_BLOCKLIST:
                blocked.append(flag_name)
                # 如果是 --flag value 形式 (flag 单独一个 str, value 在下一个)
                # 且下一个参数不以 -- 开头, 跳过 value
                if "=" not in arg and i + 1 < len(args) and not args[i + 1].startswith("--"):
                    i += 2
                    continue
                i += 1
                continue
        filtered.append(arg)
        i += 1
    return filtered, blocked


def build_command(cfg):
    """根据配置字典构造 Nuitka 命令行参数列表。

    返回: (cmd, blocked_flags)
      cmd: 构造好的命令行参数列表; 找不到可用解释器时返回 ([], [])
      blocked_flags: extra_args 里被拦截的 flag 名列表 (UI 已管控, 不允许覆盖)
    """
    python = resolve_python()
    if not python:
        return [], []
    cmd = [python, "-m", "nuitka"]

    mode = cfg.get("mode", "onefile")
    if mode == "module":
        cmd.append("--module")
    else:
        cmd.append("--standalone")
        if mode == "onefile":
            cmd.append("--onefile")

    if cfg.get("output_dir"):
        cmd.append("--output-dir=%s" % cfg["output_dir"])
    if cfg.get("output_filename"):
        cmd.append("--output-filename=%s" % cfg["output_filename"])

    # 控制台模式: 仅 Windows 有效
    # Nuitka 2.0+ 统一使用 --windows-console-mode; 旧参数 --enable-console 在 4.x
    # 已废弃(只触发 WARNING, 后续版本会移除), 不再生成
    if os.name == "nt":
        cmd.append("--windows-console-mode=%s"
                   % ("force" if cfg.get("console") else "disable"))
    # Linux / macOS 默认带控制台, 无需该参数

    # 图标: --windows-icon-from-ico 仅 Windows 有效; 跨平台用 --include-data-files 打进去
    if cfg.get("icon"):
        if os.name == "nt":
            cmd.append("--windows-icon-from-ico=%s" % cfg["icon"])
        # 把图标文件一并打进产物, 供运行时加载任务栏图标 (全平台通用)
        cmd.append("--include-data-files=%s=%s" % (cfg["icon"],
                                                   os.path.basename(cfg["icon"])))

    for plugin in cfg.get("plugins") or []:
        cmd.append("--enable-plugin=%s" % plugin)

    lto = cfg.get("lto", "auto")
    if lto in ("yes", "no"):
        cmd.append("--lto=%s" % lto)

    try:
        jobs = int(cfg.get("jobs") or 0)
    except (TypeError, ValueError):
        jobs = 0
    if jobs > 1:
        cmd.append("--jobs=%d" % jobs)

    # 始终自动确认下载(含首次 MinGW64 编译器),避免无控制台窗口时被询问而卡住
    cmd.append("--assume-yes-for-downloads")
    if cfg.get("remove_output"):
        cmd.append("--remove-output")

    for item in cfg.get("data_dirs") or []:
        cmd.append("--include-data-dir=%s" % item)
    for item in cfg.get("data_files") or []:
        cmd.append("--include-data-files=%s" % item)
    for name in cfg.get("include_packages") or []:
        cmd.append("--include-package=%s" % name)
    for name in cfg.get("include_modules") or []:
        cmd.append("--include-module=%s" % name)
    for name in cfg.get("exclude_modules") or []:
        cmd.append("--nofollow-import-to=%s" % name)

    # Windows 元数据 (版本号/公司名/版权等) — 仅 Windows 有意义
    if os.name == "nt":
        meta = (
            ("company_name", "--company-name"),
            ("product_name", "--product-name"),
            ("file_version", "--file-version"),
            ("product_version", "--product-version"),
            ("file_description", "--file-description"),
            ("copyright", "--copyright"),
        )
        for key, flag in meta:
            val = (cfg.get(key) or "").strip()
            if key in ("file_version", "product_version") and val:
                val = _sanitize_version(val)  # 版本号必须为数字点分, 自动去掉 V 前缀
            if val:
                cmd.append("%s=%s" % (flag, val))

    # extra_args: 先拆再过滤 UI 已管控的 flag, 防止覆盖 builder 构造的值
    raw_extra = _split_extra(cfg.get("extra_args") or "")
    filtered_extra, blocked_flags = _filter_extra_args(raw_extra)
    cmd.extend(filtered_extra)

    script = (cfg.get("script") or "").strip()
    if script:
        # 目标脚本同目录存在 styles/*.qss 时(工具自身布局), 一并打进产物,
        # 供运行时加载亮/暗主题样式(放到 dist 的 styles/ 子目录)。
        style_dir = os.path.join(os.path.dirname(os.path.abspath(script)), "styles")
        if os.path.isdir(style_dir) and any(
                f.lower().endswith(".qss") for f in os.listdir(style_dir)):
            cmd.append("--include-data-files=%s=styles/" %
                       os.path.join(style_dir, "*.qss"))
        cmd.append(script)
    return cmd, blocked_flags


def _detect_qt_plugin_dirs(python_exe):
    """通过指定 Python 解释器探测 PyQt5/PyQt6/PySide2/PySide6 的插件目录

    适配多种安装布局: PyQt5/Qt5/plugins (新) vs PyQt5/plugins (旧)。
    返回已找到且含 platforms 子目录的绝对路径列表, 找不到返回 []。
    """
    # 内嵌 probe 脚本内部有合法的 try/except/pass, 无需顶层再检查
    probe = (
        "import os, importlib.util as u\n"
        "dirs=[]\n"
        "for b in ['PyQt5','PyQt6','PySide2','PySide6']:\n"
        "    if not u.find_spec(b): continue\n"
        "    try:\n"
        "        m=__import__(b); d=os.path.dirname(m.__file__)\n"
        "        for sub in ['Qt5/plugins','Qt6/plugins','plugins']:\n"
        "            c=os.path.join(d,sub)\n"
        "            if os.path.isdir(c) and os.path.isdir(os.path.join(c,'platforms')):\n"
        "                dirs.append(os.path.normpath(c)); break\n"
        "    except Exception: pass\n"
        "seen=set()\n"
        "for p in dirs:\n"
        "    n=os.path.normcase(os.path.abspath(p))\n"
        "    if n not in seen: seen.add(n); print(p)\n"
    )
    try:
        proc = subprocess.run(
            [python_exe, "-c", probe],
            capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if proc.returncode == 0:
            return [line.strip() for line in proc.stdout.strip().splitlines() if line.strip()]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return []


def _build_env(cfg, log_queue):
    """构造 Nuitka 子进程的环境变量, 自动设置:
    - CL=/utf-8: MSVC UTF-8 编译 (仅 Windows)
    - NUITKA_CACHE_DIR: 重定向缓存到 output_dir/.nuitka_cache (规避沙箱/权限问题)
    - QT_PLUGIN_PATH / QT_QPA_PLATFORM_PLUGIN_PATH: 修复 PyQt5 等在新布局下的插件检测
    """
    env = os.environ.copy()
    if os.name == "nt":
        env["CL"] = "/utf-8"   # MSVC UTF-8 源文件编译

    # 1) Nuitka 缓存目录重定向 (NUITKA_CACHE_DIR 官方支持)
    if cfg:
        output_dir = (cfg.get("output_dir") or "").strip()
        if not output_dir:
            script_dir = os.path.dirname((cfg.get("script") or "").strip())
            if script_dir:
                output_dir = os.path.join(script_dir, "dist")
        if output_dir:
            cache_dir = os.path.join(os.path.abspath(output_dir), ".nuitka_cache")
            # Nuitka 4.2.x 在 NUITKA_CACHE_DIR 未预创建时, module-cache/ 等子目录会触发
            # FileNotFoundError (Nuitka 只 open 文件不 mkdir 父目录)。这里预创建根目录兜底。
            try:
                os.makedirs(cache_dir, exist_ok=True)
            except OSError:
                pass  # 权限或路径问题, 让 Nuitka 自己处理
            env["NUITKA_CACHE_DIR"] = cache_dir
            log_queue.put(("line", "[环境] Nuitka 缓存目录: %s" % cache_dir))

    # Qt 插件目录自动探测 (修复 PyQt5/PySide 在 Python 3.13+ 上的布局问题)
    # 仅真实构建(cfg 非空)需要; pip 安装等辅助进程跳过, 省去无谓的探测开销
    python_exe = resolve_python() if cfg is not None else None
    if python_exe:
        qt_dirs = _detect_qt_plugin_dirs(python_exe)
        if qt_dirs:
            env["QT_PLUGIN_PATH"] = os.pathsep.join(qt_dirs)
            # QT_QPA_PLATFORM_PLUGIN_PATH 只取第一个 (一般只有一个绑定被实际使用)
            env["QT_QPA_PLATFORM_PLUGIN_PATH"] = qt_dirs[0]
            log_queue.put(("line", "[环境] Qt 插件目录: %s" % ", ".join(qt_dirs)))

    return env


def _mask_path_arg(arg):
    """命令回显脱敏: 路径参数只显示文件名, 避免日志泄露绝对路径。

    - 保留 --flag=value 里的 flag 名和等号 (自解释)
    - 值若包含路径分隔符, 只取最后一段 basename
    - 解释器路径 (cmd[0]) 也会被脱敏
    """
    if not arg:
        return arg
    # --flag=value 形式
    if "=" in arg and not arg.startswith("="):
        flag, _, val = arg.partition("=")
        # value 可能含路径
        if os.sep in val or "/" in val:
            val = os.path.basename(val.rstrip(os.sep).rstrip("/"))
        return "%s=%s" % (flag, val)
    # 独立路径参数 (脚本文件 / 解释器)
    if os.sep in arg or "/" in arg:
        return os.path.basename(arg)
    return arg


def _has_zstandard(python):
    """探测指定解释器是否安装了 onefile 压缩依赖 zstandard"""
    try:
        proc = subprocess.run(
            [python, "-c",
             "import importlib.metadata as m;print(m.version('zstandard'))"],
            capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def ensure_onefile_compression(python, log_queue, stop_event):
    """确保 onefile 载荷压缩依赖 zstandard 可用, 返回是否继续构建。

    Nuitka 的 onefile 模式用 zstandard 压缩载荷。缺失时 Nuitka 不会失败,
    只会退化为未压缩产物(体积大、启动更慢), 容易被误认为"打包异常"。
    这里在构建前主动检测并自动安装; 安装失败仅警告并继续。
    """
    if _has_zstandard(python):
        return True
    log_queue.put(("warn", "[环境] 缺少 onefile 压缩依赖 zstandard, 正在自动安装..."))
    code = run_process([python, "-m", "pip", "install", "zstandard"],
                       cwd=None, log_queue=log_queue, stop_event=stop_event)
    if code == -2:
        log_queue.put(("error", "[已取消] 停止安装 zstandard, 打包中止。"))
        return False
    if code == 0 and _has_zstandard(python):
        log_queue.put(("ok", "[环境] zstandard 安装完成, onefile 将启用压缩。"))
    else:
        log_queue.put(("warn", "[环境] zstandard 安装失败(可能无网络), "
                               "本次将生成未压缩的 onefile 产物。"
                               "可稍后手动执行: pip install zstandard"))
    return True


def run_build(log_queue, stop_event, cfg):
    """在线程中执行 Nuitka 打包, 日志逐行放入 log_queue

    参数顺序与 BuildWorker 约定一致: (log_queue, stop_event, cfg)
    log_queue 消息格式: ("cmd",命令行) / ("line", 文本) / ("error", 文本) / ("done", 退出码)
    """
    # UI 线程的 os.path.isfile 只是快路径预检; 从 UI 检查到 Nuitka 实际读文件之间
    # 有数百毫秒间隔, 本地攻击者可在窗口内替换目标脚本/图标。
    # 这里在后台线程启动后立即校验, 拿真实 I/O 时再确认一次。
    script = (cfg.get("script") or "").strip()
    if script and not os.path.isfile(script):
        log_queue.put(("error",
                       "打包被中止: 主脚本文件在启动时已不存在 (%s)。"
                       "可能被其他程序删除或移动。" % script))
        log_queue.put(("done", -1))
        return
    if cfg.get("icon") and not os.path.isfile(cfg["icon"]):
        log_queue.put(("error",
                       "图标文件在启动时已不存在 (%s), 请重新选择后重试。" % cfg["icon"]))
        log_queue.put(("done", -1))
        return

    cmd, blocked_flags = build_command(cfg)
    if not cmd:
        log_queue.put(("error", "还没有找到可用的 Python 解释器（需要先安装 Nuitka）。"
                               "请安装 Python 后执行 pip install nuitka，"
                               "或在「解释器」页选择一个已装好 Nuitka 的解释器。"))
        log_queue.put(("done", -1))
        return
    if blocked_flags:
        log_queue.put(("warn",
                       "已忽略 UI 已管控的高级参数: %s (请使用表单对应字段)"
                       % ", ".join(blocked_flags)))
    # onefile 压缩依赖: zstandard 缺失会导致产物不压缩(体积大且启动慢)
    if (cfg.get("mode") or "onefile") == "onefile":
        if not ensure_onefile_compression(cmd[0], log_queue, stop_event):
            log_queue.put(("done", -2))
            return
    # 回显脱敏: 去掉 PowerShell 前缀, 路径只显示 basename, 防止日志泄露项目位置
    masked_cmd = " ".join(_mask_path_arg(a) for a in cmd)
    log_queue.put(("cmd", masked_cmd))
    code = run_process(cmd, cwd=os.path.dirname(cfg.get("script") or "") or None,
                       log_queue=log_queue, stop_event=stop_event, cfg=cfg)
    log_queue.put(("done", code))


def _kill_process_tree(proc):
    """跨平台硬杀整个进程树。

    Nuitka 内部用 subprocess.Popen spawn scons / gcc / clang 等子进程,
    这些子进程继承了 stdout pipe 并在主进程 terminate/kill 后可能还在写。
    必须杀掉进程树 + 关闭 pipe, 才能让 pump 线程停止。
    """
    pid = proc.pid
    if os.name == "nt":
        # Windows: taskkill /T /F 杀进程树 (包括所有后代)
        # CREATE_NEW_PROCESS_GROUP 让子进程成为新进程组 leader, /T 能追踪所有后代
        sysroot = os.environ.get("windir", r"C:\Windows")
        taskkill_exe = os.path.join(sysroot, "System32", "taskkill.exe")
        try:
            subprocess.run(
                [taskkill_exe, "/T", "/F", "/PID", str(pid)],
                capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        proc.kill()   # 兜底
    else:
        import signal
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (AttributeError, OSError):
            proc.kill()
    # 立刻关闭 stdout pipe, 让 pump 线程的 for-in 迭代器停止
    try:
        proc.stdout.close()
    except OSError:
        pass
    # 等待 2 秒确保释放资源
    try:
        proc.wait(timeout=2)
    except (subprocess.TimeoutExpired, OSError):
        pass


def run_process(cmd, cwd, log_queue, stop_event, cfg=None):
    """启动子进程, 逐行输出日志到 log_queue, 支持通过 stop_event 取消

    返回退出码: 0 成功, -1 启动失败, -2 用户取消

    stdout 行 → ("line", text)   — 普通输出 (Nuitka INFO 级)
    stderr 行 → ("error", text)  — 错误/警告 (Nuitka FATAL/WARNING 级)
    """
    try:
        # CREATE_NO_WINDOW 仅 Windows 存在; 非 Windows 传 0, 并用 start_new_session
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NO_WINDOW
            # CREATE_NEW_PROCESS_GROUP 让子进程成为新进程组 leader,
            # 方便 taskkill /T 追踪全部后代 (scons, gcc 等)
            creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            creationflags=creationflags,
            start_new_session=(os.name != "nt"),
            cwd=cwd or None,
            env=_build_env(cfg, log_queue),
        )
    except Exception as exc:
        log_queue.put(("error", "无法启动命令: %s" % exc))
        return -1
    _register_proc(proc)

    def _pump(pipe, kind):
        """通用行流读取: kind='line' 走 stdout (普通输出), kind='error' 走 stderr (错误)"""
        try:
            for line in pipe:
                stripped = line.rstrip("\n")
                if stripped:
                    log_queue.put((kind, stripped))
        except (ValueError, OSError):
            # pipe.close() 后迭代器抛 ValueError / OSError, 忽略
            pass

    # 注意: Nuitka 4.x 所有 INFO/WARNING/FATAL 输出都走 stderr, stdout 基本为空。
    # 这里 stderr 也走 "line" kind, 让 _on_output 能捕获进度关键字。
    # 日志分级交给 _classify_line_level 按内容自动上色, 不再依赖 pipe 来源。
    threading.Thread(target=_pump, args=(proc.stdout, "line"),
                     daemon=True).start()
    threading.Thread(target=_pump, args=(proc.stderr, "line"),
                     daemon=True).start()

    try:
        while proc.poll() is None:
            if stop_event.wait(0.2):
                _kill_process_tree(proc)
                log_queue.put(("line", "[已取消]"))
                return -2
        return proc.returncode
    finally:
        _unregister_proc(proc)
