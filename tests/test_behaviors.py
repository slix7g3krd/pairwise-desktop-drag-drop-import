"""六个缺陷修复点的行为测试（在契约测试之外补充）。"""

import os

import pytest

from desktop import dropimport as mod


# ---- 1. 拖拽按深度计数 ----------------------------------------------------

def test_depth_count_balances_child_enter_leave():
    # 在子元素间移动会产生 leave + enter，深度保持不变，遮罩不闪烁。
    events = ["dragenter", "dragenter", "dragleave", "dragenter", "dragleave", "dragleave"]
    assert mod.drp_depth_count(*events) == 0


def test_depth_count_never_negative():
    assert mod.drp_depth_count(0, "dragleave") == 0
    assert mod.drp_depth_count(2, "dragleave") == 1


def test_depth_terminal_events_reset_to_zero():
    assert mod.drp_depth_count("dragenter", "dragenter", "drop") == 0
    assert mod.drp_depth_count("dragenter", "blur") == 0
    assert mod.drp_depth_count("dragenter", "dragcancel") == 0
    assert mod.drp_depth_count(["dragenter"], initial=3) == 4


def test_dragover_does_not_change_depth():
    assert mod.drp_depth_count("dragenter", "dragover", "dragover") == 1


# ---- 2. 文件夹按递归展开 --------------------------------------------------

def test_folder_expand_recursive(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.txt").write_text("b")
    deep = sub / "deep"
    deep.mkdir()
    (deep / "c.log").write_text("c")

    files = mod.drp_folder_expand(str(tmp_path))
    assert sorted(os.path.basename(p) for p in files) == ["a.txt", "b.txt", "c.log"]
    assert all(os.path.isfile(p) for p in files)


def test_folder_expand_plain_file_kept(tmp_path):
    f = tmp_path / "single.bin"
    f.write_bytes(b"x")
    assert mod.drp_folder_expand(str(f)) == [str(f)]


def test_folder_expand_virtual_tree():
    tree = {
        "path": "/root",
        "type": "dir",
        "children": [
            {"path": "/root/top.txt"},
            {"name": "sub", "children": [{"path": "/root/sub/inner.md"}]},
        ],
    }
    assert mod.drp_folder_expand(tree) == ["/root/top.txt", "/root/sub/inner.md"]


# ---- 3. 冲突按重命名策略 --------------------------------------------------

def test_conflict_rename_appends_counter():
    assert mod.drp_conflict_rename("a.txt", {"a.txt"}) == "a (1).txt"
    assert mod.drp_conflict_rename("a.txt", {"a.txt", "a (1).txt"}) == "a (2).txt"


def test_conflict_rename_no_extension_and_batch():
    assert mod.drp_conflict_rename("notes", {"notes"}) == "notes (1)"
    result = mod.drp_conflict_rename(["a.txt", "a.txt", "a.txt"], existing={"a.txt"})
    assert result == ["a (1).txt", "a (2).txt", "a (3).txt"]
    # 绝不返回已被占用的名字（不覆盖）。
    assert len(set(result)) == len(result)


def test_conflict_rename_keeps_directory():
    out = mod.drp_conflict_rename("/data/in.csv", {"/data/in.csv"})
    assert out == os.path.join("/data", "in (1).csv")


def test_conflict_rename_case_insensitive_option():
    assert mod.drp_conflict_rename("A.TXT", {"a.txt"}, case_sensitive=False) == "A (1).TXT"


# ---- 4. 状态按拖拽会话结束 ------------------------------------------------

def test_session_blur_terminates_session():
    state = mod.drp_session_end("dragstart", "dragenter", "blur")
    assert state["active"] is False
    assert state["depth"] == 0
    assert state["ended"] is True
    assert state["end_reason"] == "blur"
    assert state["overlay"] is False


def test_session_drop_ends_and_late_events_ignored():
    state = mod.drp_session_end("dragstart", "dragenter", "drop", "dragenter")
    assert state["active"] is False
    assert state["depth"] == 0
    assert state["end_reason"] == "drop"


def test_session_overlay_tracks_depth():
    state = mod.drp_session_end("dragstart", "dragenter", "dragenter", "dragleave")
    assert state["active"] is True
    assert state["depth"] == 1
    assert state["overlay"] is True
    end = mod.drp_session_end("dragleave", state=state)
    assert end["overlay"] is False


# ---- 5. 读取按落盘完成 ----------------------------------------------------

def test_read_after_flush_waits_for_stable_size():
    samples = [
        (0, 1),
        (10, 2),
        (10, 2),  # 连续两次 (10, 2) 后才稳定
    ]
    sleeps = []
    result = mod.drp_read_after_flush(
        "/tmp/dropped.bin",
        stat_func=samples,
        sleep_func=sleeps.append,
        read_func=lambda _p: b"0123456789",
        interval=0.01,
    )
    assert result["size"] == 10
    assert result["data"] == b"0123456789"
    assert result["samples"] == 3
    assert len(sleeps) == 2  # 每次未稳定采样后等待一次


def test_read_after_flush_empty_file_stable_zero():
    result = mod.drp_read_after_flush(
        "/tmp/empty.bin",
        stat_func=[(0, 7), (0, 7)],
        sleep_func=lambda _i: None,
        read_func=lambda _p: b"",
    )
    assert result["size"] == 0
    assert result["data"] == b""
    assert result["stable"] is True


def test_read_after_flush_timeout():
    def growing(_path):
        growing.n += 1
        return (growing.n, growing.n)
    growing.n = 0

    fake_clock = {"t": 0.0}

    def clock():
        fake_clock["t"] += 1.0
        return fake_clock["t"]

    with pytest.raises(TimeoutError):
        mod.drp_read_after_flush(
            "/tmp/growing.bin",
            stat_func=growing,
            sleep_func=lambda _i: None,
            clock_func=clock,
            timeout=0.5,
            max_iterations=5,
        )


# ---- 6. 遮罩按命中区域 ----------------------------------------------------

def test_overlay_hit_only_inside_target():
    target = (10, 20, 100, 80)  # x, y, w, h
    assert mod.drp_overlay_hit((50, 60), target, depth=1) is True
    assert mod.drp_overlay_hit((5, 5), target, depth=1) is False
    # 边界为半开区间，右/下边界不算命中。
    assert mod.drp_overlay_hit((110, 100), target, depth=1) is False


def test_overlay_hit_requires_depth():
    target = {"left": 0, "top": 0, "right": 50, "bottom": 50}
    assert mod.drp_overlay_hit({"x": 10, "y": 10}, target, depth=0) is False
    assert mod.drp_overlay_hit({"x": 10, "y": 10}, target, depth=2) is True
    assert mod.drp_overlay_hit(1) is False


# ---- 流水线 ---------------------------------------------------------------

def test_full_pipeline_folder_and_conflicts(tmp_path):
    folder = tmp_path / "drop"
    folder.mkdir()
    (folder / "a.txt").write_text("hello")
    (folder / "b.txt").write_text("world")

    paths = mod.load_dropimport({"files": [str(folder)]})
    items = mod.build_dropimport(paths=paths, existing_names={"a.txt"})
    assert len(items) == 2
    by_name = {i["original_name"]: i for i in items}
    assert by_name["a.txt"]["name"] == "a (1).txt"
    assert by_name["a.txt"]["renamed"] is True
    assert by_name["b.txt"]["renamed"] is False

    view = mod.render_dropimport(items)
    assert view["count"] == 2
    assert view["empty"] is False

    report = mod.validate_dropimport(items)
    assert report["ok"] is True

    metrics = mod.metrics_dropimport(items)
    assert metrics["file_count"] == 2
    assert metrics["renamed_count"] == 1


def test_load_dedupes_and_strips_uri():
    paths = mod.load_dropimport(["file:///tmp/a.txt", "/tmp/a.txt", "/tmp/b.txt"])
    assert paths == ["/tmp/a.txt", "/tmp/b.txt"]


def test_audit_records_lifecycle():
    records = mod.audit_dropimport("dragstart", "dragenter", "blur")
    assert [r["kind"] for r in records] == ["start", "enter", "blur"]
    assert records[-1]["active_after"] is False
    # 默认时钟为递增序号，审计输出确定可复现。
    assert [r["ts"] for r in records] == [1, 2, 3]


def test_fallback_preserves_queued_paths():
    desc = mod.fallback_dropimport("drag_cancelled", paths=["/tmp/a.txt"])
    assert desc["mode"] == "manual_picker"
    assert desc["queued_count"] == 1
    assert desc["retry_available"] is True


def test_determinism_fingerprint_stable():
    r1 = mod.determinism_dropimport([{"path": "b"}, {"path": "a"}])
    r2 = mod.determinism_dropimport([{"path": "a"}, {"path": "b"}])
    assert r1["order"] == r2["order"] == ["a", "b"]
    assert r1["fingerprint"] == r2["fingerprint"]
    assert r1["stable"] is True


def test_replay_reproduces_session_and_drops():
    events = [
        "dragstart",
        "dragenter",
        {"type": "drop", "files": ["/tmp/a.txt", "file:///tmp/b.txt"]},
    ]
    result = mod.replay_dropimport(events)
    assert result["active"] is False
    assert result["end_reason"] == "drop"
    assert result["event_count"] == 3
    assert result["drops"] == [["/tmp/a.txt", "/tmp/b.txt"]]
