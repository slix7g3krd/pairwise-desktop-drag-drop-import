import pytest
import desktop.dropimport as mod

CASES = [
    ("drp_depth_count", (1,)),
    ("drp_folder_expand", (1,)),
    ("drp_conflict_rename", (1,)),
    ("drp_session_end", (1,)),
    ("drp_read_after_flush", (1,)),
    ("drp_overlay_hit", (1,)),
    ("load_dropimport", (1,)),
    ("build_dropimport", (1,)),
    ("render_dropimport", (1,)),
    ("validate_dropimport", (1,)),
    ("metrics_dropimport", (1,)),
    ("audit_dropimport", (1,)),
    ("fallback_dropimport", (1,)),
    ("determinism_dropimport", (1,)),
    ("replay_dropimport", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
