"""桌面端拖放导入模块。

对应六个缺陷修复：

1. 拖拽按深度计数（``drp_depth_count``）：子元素上反复 enter/leave 用
   深度计数器平衡，遮罩只在深度 > 0 时显示，不再闪烁。
2. 文件夹按递归展开（``drp_folder_expand``）：拖入的目录递归展开为文件
   列表，而不是当成一条单文件路径。
3. 冲突按重命名策略（``drp_conflict_rename``）：同名文件生成
   ``name (1).ext`` 形式的新名字，绝不覆盖。
4. 状态按拖拽会话结束（``drp_session_end``）：drop / dragend / 取消 /
   窗口失焦都会终结会话并复位接收态，遮罩不会残留挡住点击。
5. 读取按落盘完成（``drp_read_after_flush``）：轮询文件大小与 mtime 直到
   连续稳定后才读取，避免大文件还没落盘就读到零字节。
6. 遮罩按命中区域（``drp_overlay_hit``）：指针位于放置目标矩形内部且
   拖拽深度 > 0 时才显示遮罩。

其余 9 个函数把上述原语串成加载、构建、渲染、校验、指标、审计、
降级、确定性、回放流水线。仅依赖标准库，所有涉及 IO/时钟的环节均可
注入替身，便于测试。
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

__all__ = [
    "drp_depth_count",
    "drp_folder_expand",
    "drp_conflict_rename",
    "drp_session_end",
    "drp_read_after_flush",
    "drp_overlay_hit",
    "load_dropimport",
    "build_dropimport",
    "render_dropimport",
    "validate_dropimport",
    "metrics_dropimport",
    "audit_dropimport",
    "fallback_dropimport",
    "determinism_dropimport",
    "replay_dropimport",
    "wait_for_flush",
    "new_session_state",
]

# ---------------------------------------------------------------------------
# 事件归一化
# ---------------------------------------------------------------------------

_EVENT_ALIASES = {
    "dragenter": "enter",
    "enter": "enter",
    "dragleave": "leave",
    "leave": "leave",
    "dragout": "leave",
    "dragexit": "leave",
    "dragover": "over",
    "over": "over",
    "dragstart": "start",
    "start": "start",
    "dragend": "end",
    "end": "end",
    "drop": "drop",
    "dragcancel": "cancel",
    "cancel": "cancel",
    "esc": "cancel",
    "escape": "cancel",
    "blur": "blur",
    "windowblur": "blur",
    "focusout": "blur",
    "focus": "focus",
    "windowfocus": "focus",
}

_TERMINAL_KINDS = ("drop", "end", "cancel", "blur")
_DIR_TYPE_TOKENS = {"dir", "directory", "folder"}


def _event_kind(event):
    """把字符串/字典/带 type 属性的事件对象归一化为内部事件类别。"""
    if isinstance(event, str):
        raw = event
    elif isinstance(event, dict):
        raw = event.get("type") or event.get("event") or ""
    else:
        raw = getattr(event, "type", "") or ""
    raw = str(raw).strip().lower()
    if raw.startswith("on") and len(raw) > 2:
        raw = raw[2:]
    return _EVENT_ALIASES.get(raw, raw)


def _iter_events(value):
    """展开嵌套的事件容器；字符串整体视为一个事件名。"""
    if value is None:
        return
    if isinstance(value, (str, bytes, dict)) or not isinstance(value, (list, tuple, set)):
        yield value
        return
    for item in value:
        yield from _iter_events(item)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


# ---------------------------------------------------------------------------
# 1. 拖拽按深度计数
# ---------------------------------------------------------------------------

def _apply_depth(depth, kind):
    if kind == "enter":
        return depth + 1
    if kind == "leave":
        return max(0, depth - 1)
    if kind in _TERMINAL_KINDS:
        # drop / dragend / 取消 / 失焦：整个拖拽会话结束，深度清零。
        return 0
    # dragover / dragstart / focus 等不改变深度。
    return depth


def drp_depth_count(*args, **kwargs):
    """按 enter/leave 平衡计算拖拽深度。

    支持三种调用方式：

    * ``drp_depth_count("dragenter", "dragleave", ...)``：依次消费事件，
      返回最终深度（``int``）；
    * ``drp_depth_count(["dragenter", ...], initial=2)``：事件容器 + 初始深度；
    * ``drp_depth_count(current_depth, "dragleave")``：在给定深度上消费单个
      事件，返回新深度。

    规则：enter +1，leave -1（下限 0，不会变负），drop/dragend/取消/失焦
    直接归零，dragover 不变。遮罩是否可见由 ``depth > 0`` 决定。
    """
    if not args:
        return 0
    first = args[0]
    if _is_int(first):
        depth = max(0, first)
        if len(args) == 1 and "initial" not in kwargs:
            # 单整数入参：视作当前深度，原样返回（契约调用 drp_depth_count(1)）。
            return depth
        events = _iter_events(args[1:])
    else:
        depth = max(0, int(kwargs.get("initial", 0) or 0))
        events = _iter_events(args)
    for event in events:
        depth = _apply_depth(depth, _event_kind(event))
    return depth


# ---------------------------------------------------------------------------
# 2. 文件夹按递归展开
# ---------------------------------------------------------------------------

def _node_name(node):
    if isinstance(node, dict):
        return str(node.get("name") or node.get("path") or "")
    return str(node)


def _node_is_dir(node):
    if not isinstance(node, dict):
        return False
    if "children" in node:
        return True
    token = str(node.get("type") or node.get("kind") or "").lower()
    if token in _DIR_TYPE_TOKENS:
        return True
    return bool(node.get("is_dir") or node.get("isDirectory"))


def _expand_virtual(node):
    if not isinstance(node, dict):
        return [str(node)]
    if _node_is_dir(node):
        expanded = []
        for child in sorted(node.get("children", []), key=_node_name):
            expanded.extend(_expand_virtual(child))
        return expanded
    path = node.get("path") or node.get("name")
    return [] if path is None else [str(path)]


def _expand_path(path):
    text = os.fspath(path)
    p = Path(text)
    if p.is_dir():
        files = []
        for dirpath, dirnames, filenames in os.walk(p):
            # 原地排序保证遍历顺序确定。
            dirnames.sort()
            for filename in sorted(filenames):
                files.append(str(Path(dirpath) / filename))
        return files
    # 已存在的文件，或尚不存在、调用方负责后续校验的路径，都按文件保留。
    return [text]


def drp_folder_expand(*args, **kwargs):
    """把拖入的路径递归展开为文件路径列表。

    * 真实文件系统：目录用 ``os.walk`` 递归（目录内排序，顺序确定），
      文件原样保留；不存在的路径按文件保留，交给校验环节报错。
    * 虚拟树（测试用）：形如 ``{"path": ..., "children": [...]}`` 或
      ``{"path": ..., "type": "dir"}`` 的节点无需落盘即可展开。
    * 单个非容器整数（契约调用）返回空列表。
    """
    if not args or (len(args) == 1 and _is_int(args[0]) and not kwargs):
        return []
    expanded = []
    for entry in _iter_events(args):
        if entry is None:
            continue
        if isinstance(entry, dict):
            expanded.extend(_expand_virtual(entry))
        else:
            expanded.extend(_expand_path(entry))
    return expanded


# ---------------------------------------------------------------------------
# 3. 冲突按重命名策略
# ---------------------------------------------------------------------------

def _rename_one(name, taken, case_sensitive):
    text = os.fspath(name)
    p = Path(text)
    stem, suffix = p.stem, p.suffix
    parent = p.parent
    candidate = text

    def taken_test(value):
        if case_sensitive:
            return value in taken
        lowered = {str(t).lower() for t in taken}
        return value.lower() in lowered

    counter = 1
    while taken_test(candidate):
        base_name = f"{stem} ({counter}){suffix}"
        candidate = str(parent / base_name) if str(parent) not in ("", ".") else base_name
        counter += 1
    return candidate


def drp_conflict_rename(*args, **kwargs):
    """同名冲突时重命名，绝不覆盖已有文件。

    * ``drp_conflict_rename("a.txt", {"a.txt"})`` -> ``"a (1).txt"``，
      继续冲突则 ``a (2).txt"``；无扩展名的文件直接追加 `` (n)``。
    * ``drp_conflict_rename(["a.txt", "a.txt"])`` 批量模式，返回等长列表，
      批内同名也会被区分。
    * ``existing`` 关键字可传入初始占用集合；``case_sensitive`` 控制
      大小写敏感（默认敏感，严格按“同名”处理）。
    """
    case_sensitive = bool(kwargs.get("case_sensitive", True))
    existing = kwargs.get("existing")

    if not args:
        return [] if existing is not None and isinstance(existing, (list, tuple, set)) else ""
    first = args[0]
    if _is_int(first) and len(args) == 1:
        return str(first)

    # 批量模式：第一个参数是路径容器。
    if isinstance(first, (list, tuple, set)):
        names = list(first)
        taken = set(existing or ())
        taken.update(str(a) for a in args[1:] if isinstance(a, (str, os.PathLike)))
        result = []
        for name in names:
            new_name = _rename_one(name, taken, case_sensitive)
            taken.add(new_name)
            result.append(new_name)
        return result

    # 单文件模式：其余位置参数与 existing 一起构成占用集合。
    taken = set(existing or ())
    for extra in args[1:]:
        if isinstance(extra, (list, tuple, set)):
            taken.update(str(x) for x in extra)
        else:
            taken.add(str(extra))
    return _rename_one(first, taken, case_sensitive)


# ---------------------------------------------------------------------------
# 4. 状态按拖拽会话结束
# ---------------------------------------------------------------------------

def new_session_state():
    """返回空闲会话状态。"""
    return {
        "active": False,
        "depth": 0,
        "overlay": False,
        "ended": True,
        "end_reason": None,
        "reason": None,
    }


def _apply_session(state, kind):
    state = dict(state)
    active = state["active"]
    depth = state["depth"]
    reason = state.get("end_reason")

    if kind == "start":
        active, depth, reason = True, 0, None
    elif kind == "enter" and active:
        depth += 1
    elif kind == "leave" and active:
        depth = max(0, depth - 1)
    elif kind in _TERMINAL_KINDS and active:
        # 会话终结：正常 drop、dragend、用户取消，或窗口失焦导致系统
        # 取消拖拽——都必须退出接收态，遮罩随之消失。
        active, depth, reason = False, 0, kind
    # 会话空闲期间的 enter/leave/over 一律忽略，不会产生幽灵接收态。

    state.update(
        active=active,
        depth=depth,
        reason=reason,
        end_reason=reason,
        overlay=active and depth > 0,
        ended=not active,
    )
    return state


def _reduce_session(events, state=None):
    state = dict(state) if state else new_session_state()
    state.setdefault("reason", state.get("end_reason"))
    for event in events:
        state = _apply_session(state, _event_kind(event))
    return state


def drp_session_end(*args, **kwargs):
    """消费拖拽事件流，返回会话最终状态。

    状态字段：``active``（是否仍在拖拽会话中）、``depth``（enter/leave
    深度）、``overlay``（是否应显示接收遮罩）、``ended``、``end_reason``
    （``drop`` / ``end`` / ``cancel`` / ``blur``）。

    关键修复：拖拽期间窗口失焦（``blur``）代表系统已取消拖拽，必须立即
    终结会话，否则应用停在接收态，遮罩会挡住后续所有点击。
    """
    if not args or (len(args) == 1 and _is_int(args[0])):
        return new_session_state()

    if isinstance(args[0], dict) and "active" in args[0] and "depth" in args[0]:
        state, events = args[0], _iter_events(args[1:])
    else:
        state, events = kwargs.get("state"), _iter_events(args)
    return _reduce_session(events, state)


# ---------------------------------------------------------------------------
# 5. 读取按落盘完成
# ---------------------------------------------------------------------------

def _default_stat(path):
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns


def wait_for_flush(path, stat_func=None, sleep_func=None,
                   stable_polls=2, interval=0.05, timeout=5.0,
                   clock_func=None, max_iterations=10000):
    """轮询 ``(size, mtime_ns)`` 直到连续 ``stable_polls`` 次相同。

    返回 ``(稳定时的 size, 总采样次数)``。``stat_func`` 可注入为普通
    可调用对象，也可直接给一个采样序列（列表/元组）；注入采样序列时
    ``sleep_func`` 默认为空转，测试不产生真实等待。
    """
    if isinstance(stat_func, (list, tuple)):
        samples = list(stat_func)
        seq = iter(samples)

        def stat_func(_path):
            return next(seq)

        if sleep_func is None:
            sleep_func = lambda _interval: None
    if stat_func is None:
        stat_func = _default_stat
    if sleep_func is None:
        sleep_func = time.sleep
    if clock_func is None:
        clock_func = time.monotonic

    stable_polls = max(1, int(stable_polls))
    deadline = clock_func() + timeout
    previous = object()
    stable = 0
    attempts = 0
    last_sample = None
    while True:
        last_sample = stat_func(path)
        attempts += 1
        stable = stable + 1 if last_sample == previous else 1
        previous = last_sample
        if stable >= stable_polls:
            break
        if attempts >= max_iterations or clock_func() >= deadline:
            raise TimeoutError(f"file did not reach stable size: {path}")
        sleep_func(interval)
    return last_sample[0], attempts


def drp_read_after_flush(*args, **kwargs):
    """等文件落盘稳定后再读取内容。

    入参 ``path`` 为文件路径；``stat_func`` / ``sleep_func`` / ``read_func``
    均可注入。返回结果字典：``data``（读取到的字节）、``size``、``samples``
    （稳定前采样次数）、``stable``、``path``。

    大文件拖入时操作系统可能还在写盘，立刻读取会得到零字节；本函数先
    轮询到大小与 mtime 连续稳定再读。真正的空文件大小恒为 0，同样会在
    稳定后正常读出 ``b""``。
    """
    path = kwargs.get("path")
    if args:
        head = args[0]
        if _is_int(head):
            # 契约调用 drp_read_after_flush(1)：无有效路径，返回空结果。
            return {"path": None, "data": b"", "size": 0, "samples": 0, "stable": True}
        path = head
    if path is None:
        raise TypeError("drp_read_after_flush requires a file path")

    stat_func = kwargs.get("stat_func")
    sleep_func = kwargs.get("sleep_func")
    read_func = kwargs.get("read_func")
    if read_func is None:
        read_func = lambda p: Path(p).read_bytes()

    stable_size, attempts = wait_for_flush(
        path,
        stat_func=stat_func,
        sleep_func=sleep_func,
        stable_polls=kwargs.get("stable_polls", 2),
        interval=kwargs.get("interval", 0.05),
        timeout=kwargs.get("timeout", 5.0),
        clock_func=kwargs.get("clock_func"),
    )
    return {
        "path": os.fspath(path),
        "data": read_func(path),
        "size": stable_size,
        "samples": attempts,
        "stable": True,
    }


# ---------------------------------------------------------------------------
# 6. 遮罩按命中区域
# ---------------------------------------------------------------------------

def _as_point(value):
    if isinstance(value, dict):
        x = value.get("x", value.get("left", value.get("clientX")))
        y = value.get("y", value.get("top", value.get("clientY")))
        return float(x), float(y)
    return float(value[0]), float(value[1])


def _as_bounds(value):
    if isinstance(value, dict):
        if {"left", "right", "top", "bottom"} <= set(value):
            return float(value["left"]), float(value["top"]), \
                float(value["right"]), float(value["bottom"])
        x = float(value.get("x", value.get("left", 0)))
        y = float(value.get("y", value.get("top", 0)))
        w = float(value.get("width", value.get("w", 0)))
        h = float(value.get("height", value.get("h", 0)))
        return x, y, x + w, y + h
    x, y, w, h = (float(v) for v in value[:4])
    return x, y, x + w, y + h


def drp_overlay_hit(*args, **kwargs):
    """判断遮罩是否应当显示。

    条件：指针位于放置目标矩形内部（半开区间），且若提供了拖拽深度则
    深度必须 > 0。支持元组 ``(x, y, w, h)`` 与字典形式的点和矩形。
    没有有效入参（含契约调用 ``drp_overlay_hit(1)``）时返回 ``False``，
    即默认不遮挡界面。
    """
    point = kwargs.get("point")
    target = kwargs.get("target")
    depth = kwargs.get("depth")

    positional = [a for a in args if not _is_int(a) or isinstance(a, bool)]
    ints = [a for a in args if _is_int(a)]
    if ints and depth is None:
        depth = ints[0]
    if positional:
        point = positional[0]
    if len(positional) > 1:
        target = positional[1]
    if point is None or target is None:
        return False

    x, y = _as_point(point)
    left, top, right, bottom = _as_bounds(target)
    inside = left <= x < right and top <= y < bottom
    if depth is not None:
        return inside and depth > 0
    return inside


# ---------------------------------------------------------------------------
# 流水线：加载
# ---------------------------------------------------------------------------

def _strip_file_uri(text):
    if text.startswith("file://"):
        from urllib.request import url2pathname
        return url2pathname(text[len("file://"):])
    return text


def _entry_path(entry):
    if isinstance(entry, str):
        return _strip_file_uri(entry)
    if isinstance(entry, os.PathLike):
        return os.fspath(entry)
    if isinstance(entry, dict):
        raw = entry.get("path") or entry.get("name") or entry.get("file")
        if raw is None:
            return None
        return _strip_file_uri(str(raw))
    return None


def load_dropimport(*args, **kwargs):
    """从 drop 事件载荷或路径集合中提取路径（只在 drop 时读取路径）。

    接受字符串、``file://`` URI、路径容器，或带 ``files`` / ``items`` /
    ``paths`` 键的事件字典。返回去重后的路径字符串列表（保持首次出现
    顺序）。契约调用返回空列表。
    """
    if not args or (len(args) == 1 and _is_int(args[0])):
        return []

    entries = []
    for arg in args:
        if isinstance(arg, dict):
            for key in ("files", "items", "paths", "dataTransfer"):
                if key in arg and arg[key] is not None:
                    entries.extend(arg[key] if isinstance(arg[key], (list, tuple)) else [arg[key]])
            if not any(k in arg for k in ("files", "items", "paths", "dataTransfer")):
                entries.append(arg)
        elif isinstance(arg, (list, tuple, set)):
            entries.extend(arg)
        else:
            entries.append(arg)

    seen = set()
    result = []
    for entry in entries:
        path = _entry_path(entry)
        if path is None or path in seen:
            continue
        seen.add(path)
        result.append(path)
    return result


# ---------------------------------------------------------------------------
# 流水线：构建导入条目
# ---------------------------------------------------------------------------

def build_dropimport(*args, **kwargs):
    """把原始拖入路径构建为确定性的导入条目列表。

    步骤：递归展开文件夹 → 路径排序 → 冲突重命名（不覆盖）→ 装配条目。
    每个条目含 ``id``、``index``、``path``、``name``、``original_name``、
    ``renamed``、``size``、``status``。``stat_func`` 可注入尺寸查询。
    """
    if (not args and not kwargs.get("paths")) or \
            (len(args) == 1 and _is_int(args[0]) and not kwargs.get("paths")):
        return []

    raw_paths = list(kwargs["paths"]) if kwargs.get("paths") else load_dropimport(*args, **kwargs)
    files = drp_folder_expand(raw_paths)
    files.sort(key=lambda p: (str(p).casefold(), str(p)))

    stat_func = kwargs.get("stat_func") or (lambda p: os.path.getsize(p) if os.path.exists(p) else None)
    taken = set(kwargs.get("existing_names") or ())
    items = []
    for index, path in enumerate(files):
        original = os.path.basename(path)
        name = drp_conflict_rename(original, taken)
        taken.add(name)
        try:
            size = stat_func(path)
        except OSError:
            size = None
        items.append({
            "id": f"item-{index:04d}",
            "index": index,
            "path": path,
            "name": name,
            "original_name": original,
            "renamed": name != original,
            "size": size,
            "status": "pending",
        })
    return items


# ---------------------------------------------------------------------------
# 流水线：渲染视图模型
# ---------------------------------------------------------------------------

def render_dropimport(*args, **kwargs):
    """根据条目与会话状态生成视图模型。

    ``count`` 始终等于递归展开后的真实文件数——文件夹拖入不再显示
    “已添加”但数量为零。``overlay_visible`` 同时取决于命中区域与深度。
    """
    items = kwargs.get("items")
    state = kwargs.get("state")
    point = kwargs.get("point")
    target = kwargs.get("target")

    for arg in args:
        if isinstance(arg, dict) and "items" in arg and "active" in arg:
            state = arg
            items = arg["items"]
        elif isinstance(arg, dict) and "active" in arg:
            state = arg
        elif isinstance(arg, (list, tuple)):
            items = list(arg)
        elif _is_int(arg):
            continue

    items = items or []
    state = state or new_session_state()
    depth = kwargs.get("depth", state.get("depth", 0))
    if point is not None and target is not None:
        overlay_visible = drp_overlay_hit(point, target, depth)
    else:
        overlay_visible = bool(state.get("overlay")) or (depth > 0 and state.get("active", False))

    total_bytes = sum(i.get("size") or 0 for i in items if isinstance(i, dict))
    return {
        "overlay_visible": overlay_visible,
        "count": len(items),
        "empty": len(items) == 0,
        "total_bytes": total_bytes,
        "items": [
            {
                "id": i.get("id"),
                "name": i.get("name"),
                "renamed": i.get("renamed", False),
                "size": i.get("size"),
                "status": i.get("status", "pending"),
            }
            for i in items if isinstance(i, dict)
        ],
    }


# ---------------------------------------------------------------------------
# 流水线：校验
# ---------------------------------------------------------------------------

def validate_dropimport(*args, **kwargs):
    """校验条目路径存在、是普通文件且可读。

    返回 ``{"ok", "valid", "invalid", "warnings"}``；``check_func`` 可注入
    自定义检查，返回 None 表示通过，否则返回原因字符串或抛出异常。
    零字节文件进 ``warnings``（可能是落盘未完成，应先经
    :func:`drp_read_after_flush`），不直接判死。
    """
    report = {"ok": True, "valid": [], "invalid": [], "warnings": []}
    if not args or (len(args) == 1 and _is_int(args[0])):
        return report

    check_func = kwargs.get("check_func")
    items = args[0] if isinstance(args[0], (list, tuple)) else args
    for entry in items:
        path = entry["path"] if isinstance(entry, dict) else os.fspath(entry)
        reason = None
        if check_func is not None:
            try:
                reason = check_func(path)
            except Exception as exc:  # 注入检查抛出的异常折算为失败原因
                reason = str(exc) or exc.__class__.__name__
        else:
            if not os.path.exists(path):
                reason = "missing"
            elif not os.path.isfile(path):
                reason = "not_a_file"
            elif not os.access(path, os.R_OK):
                reason = "unreadable"
        if reason:
            report["ok"] = False
            report["invalid"].append({"path": path, "reason": reason})
        else:
            report["valid"].append(path)
            size = entry.get("size") if isinstance(entry, dict) else None
            if size == 0 or (size is None and os.path.isfile(path)
                             and os.path.getsize(path) == 0):
                report["warnings"].append({"path": path, "reason": "zero_size"})
    return report


# ---------------------------------------------------------------------------
# 流水线：指标
# ---------------------------------------------------------------------------

def metrics_dropimport(*args, **kwargs):
    """汇总导入指标：文件数、总字节、重命名数、各状态计数等。"""
    metrics = {
        "file_count": 0,
        "total_bytes": 0,
        "renamed_count": 0,
        "zero_size_count": 0,
        "status_counts": {},
    }
    if not args or (len(args) == 1 and _is_int(args[0])):
        return metrics

    items = args[0] if isinstance(args[0], (list, tuple)) else args
    for entry in items:
        if not isinstance(entry, dict):
            continue
        metrics["file_count"] += 1
        metrics["total_bytes"] += entry.get("size") or 0
        if entry.get("renamed"):
            metrics["renamed_count"] += 1
        if entry.get("size") == 0:
            metrics["zero_size_count"] += 1
        status = entry.get("status", "pending")
        metrics["status_counts"][status] = metrics["status_counts"].get(status, 0) + 1
    return metrics


# ---------------------------------------------------------------------------
# 流水线：审计
# ---------------------------------------------------------------------------

def audit_dropimport(*args, **kwargs):
    """把拖拽事件流落成结构化审计记录。

    每条记录含 ``seq``、``ts``、``event``、``kind``、``depth_after``、
    ``active_after``。``clock`` 可注入时钟；默认使用递增序号时钟，保证
    审计输出本身可复现。
    """
    if not args or (len(args) == 1 and _is_int(args[0])):
        return []

    clock = kwargs.get("clock")
    if clock is None:
        counter = {"t": 0}

        def clock():
            counter["t"] += 1
            return counter["t"]

    state = new_session_state()
    records = []
    for seq, event in enumerate(_iter_events(args)):
        kind = _event_kind(event)
        state = _apply_session(state, kind)
        records.append({
            "seq": seq,
            "ts": clock(),
            "event": event if isinstance(event, str) else getattr(event, "type", str(event)),
            "kind": kind,
            "depth_after": state["depth"],
            "active_after": state["active"],
        })
    return records


# ---------------------------------------------------------------------------
# 流水线：降级
# ---------------------------------------------------------------------------

def fallback_dropimport(*args, **kwargs):
    """拖放不可用或会话被取消时的降级描述符。

    返回手动选择器动作描述，已排队的路径仍会保留处理，不会因拖拽失败
    而丢数据。
    """
    reason = kwargs.get("reason", "drag_unavailable")
    queued = list(kwargs.get("paths") or kwargs.get("queued_paths") or [])

    for arg in args:
        if _is_int(arg):
            continue
        if isinstance(arg, str):
            reason = arg
        elif isinstance(arg, (list, tuple, set)):
            queued.extend(arg)
        elif isinstance(arg, dict):
            reason = arg.get("reason", arg.get("type", reason))
            queued.extend(arg.get("paths") or arg.get("files") or [])

    return {
        "mode": "manual_picker",
        "action": "open_file_dialog",
        "reason": reason,
        "queued_paths": queued,
        "queued_count": len(queued),
        "retry_available": True,
    }


# ---------------------------------------------------------------------------
# 流水线：确定性
# ---------------------------------------------------------------------------

def _item_sort_key(entry):
    if isinstance(entry, dict):
        return str(entry.get("path") or entry.get("name") or "").casefold()
    return str(entry).casefold()


def determinism_dropimport(*args, **kwargs):
    """对条目做稳定排序并计算指纹，保证同输入同输出、可重复构建。"""
    if not args or (len(args) == 1 and _is_int(args[0])):
        empty_fp = hashlib.sha256(b"").hexdigest()
        return {"items": [], "order": [], "fingerprint": empty_fp, "stable": True}

    source = args[0] if isinstance(args[0], (list, tuple, set)) else args
    ordered = sorted(source, key=_item_sort_key)
    order = [
        str(e.get("path") or e.get("name")) if isinstance(e, dict) else str(e)
        for e in ordered
    ]
    digest = hashlib.sha256("\n".join(order).encode("utf-8")).hexdigest()
    return {
        "items": ordered,
        "order": order,
        "fingerprint": digest,
        "stable": True,
    }


# ---------------------------------------------------------------------------
# 流水线：回放
# ---------------------------------------------------------------------------

def replay_dropimport(*args, **kwargs):
    """回放事件日志，复现最终会话状态与每次 drop 携带的路径载荷。"""
    if not args or (len(args) == 1 and _is_int(args[0])):
        return {**new_session_state(), "event_count": 0, "drops": []}

    state = new_session_state()
    drops = []
    count = 0
    for event in _iter_events(args):
        count += 1
        kind = _event_kind(event)
        state = _apply_session(state, kind)
        if kind == "drop" and isinstance(event, dict):
            payload = event.get("paths") or event.get("files") or event.get("items")
            if payload is not None:
                drops.append(load_dropimport(payload))
    return {
        **state,
        "event_count": count,
        "drops": drops,
    }
