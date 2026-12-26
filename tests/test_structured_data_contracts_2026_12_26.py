# -*- coding: utf-8 -*-
"""Structured data contract regression tests (Direction A, 2026-12-26).

Locks down the additive structured ``data`` payloads across high-frequency
mutating/export/sketch/assembly tools, verifies the two closed hidden
bare-string branches (``catia_chamfer`` anchor path and ``catia_set_visibility``
component path), and tests ``catia_run_plan`` chaining via ``$id.data.*``.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from catia_mcp.results import success_result
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.export import ExportTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sketcher import SketcherTools


def test_part_design_data_contract_keys_present_in_sources() -> None:
    expected = {
        PartDesignTools._pad: [
            '"sketch_name":',
            '"height":',
            '"delta_volume_mm3":',
            '"volume_before_mm3":',
            '"volume_after_mm3":',
        ],
        PartDesignTools._pocket: [
            '"feature_name":',
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"delta_volume_mm3":',
        ],
        PartDesignTools._pocket_two_sided: [
            '"feature_name":',
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"removed_mm3":',
            '"delta_volume_mm3":',
        ],
        PartDesignTools._shaft: [
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"added_mm3":',
            '"delta_volume_mm3":',
        ],
        PartDesignTools._groove: [
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"removed_mm3":',
            '"delta_volume_mm3":',
        ],
        PartDesignTools._hole: [
            '"depth":',
            '"through_all":',
            '"threaded":',
            '"delta_volume_mm3":',
        ],
        PartDesignTools._mirror: [
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"delta_volume_mm3":',
        ],
        PartDesignTools._shell: [
            '"external_thickness":',
            '"skipped_faces":',
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"delta_volume_mm3":',
        ],
        PartDesignTools._move_body: [
            '"source_body":',
            '"geoset_name":',
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"area_before_mm2":',
            '"area_after_mm2":',
            '"cog_delta_mm":',
            '"source_hidden":',
        ],
        PartDesignTools._boolean: [
            '"delta_volume_mm3":',
        ],
        PartDesignTools._split_solid: [
            '"volume_before_mm3":',
            '"volume_after_mm3":',
            '"kept_mm3":',
            '"discarded_mm3":',
            '"delta_volume_mm3":',
        ],
    }
    for fn, keys in expected.items():
        src = inspect.getsource(fn)
        for key in keys:
            assert key in src, f"{fn.__qualname__} missing {key}"


def test_hidden_bare_branches_are_now_wrapped() -> None:
    # 1. catia_chamfer anchor branch
    pd = PartDesignTools(connection=SimpleNamespace(ensure_connected=lambda: None))
    pd._edges_by_anchor = lambda *a, **k: "Resolved 2 chamfer edge(s)."  # type: ignore[method-assign]
    pd._anchor_args = lambda args: ([{"face": "top"}], 0.1)  # type: ignore[method-assign]
    res_ch = pd._chamfer({"length": 1.5, "angle": 30, "resolve_only": True})
    assert isinstance(res_ch, dict)
    assert res_ch["ok"] is True and res_ch["code"] == "OK"
    assert res_ch["tool"] == "catia_chamfer"
    assert res_ch["data"] == {"length": 1.5, "angle": 30.0, "resolve_only": True}
    assert res_ch["effects"]["modified"] is False
    assert res_ch["message"] == "Resolved 2 chamfer edge(s)."

    # 2. catia_set_visibility component branch
    pd_vis = PartDesignTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=SimpleNamespace(Name="Asm.CATProduct"),
    ))
    pd_vis._set_component_visibility = lambda name, show: "Component 'Part1.1' is now hidden."  # type: ignore[method-assign]
    res_vis = pd_vis._set_visibility("Part1.1", False)
    assert isinstance(res_vis, dict)
    assert res_vis["ok"] is True and res_vis["code"] == "OK"
    assert res_vis["tool"] == "catia_set_visibility"
    assert res_vis["data"] == {"name": "Part1.1", "show": False, "scope": "component"}
    assert res_vis["effects"]["modified"] is True


def test_export_screenshot_and_set_view_data_contracts(tmp_path) -> None:
    # catia_export
    out_step = tmp_path / "part.step"

    class _ExportDoc:
        Name = "Part1.CATPart"
        FullName = str(tmp_path / "Part1.CATPart")

        def ExportData(self, path: str, fmt: str) -> None:
            out_step.write_bytes(b"ISO-10303-21;" * 10)

    exp = ExportTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=_ExportDoc(),
        app=SimpleNamespace(DisplayFileAlerts=True),
    ))
    res_exp = exp._export(str(out_step), "step")
    assert res_exp["ok"] is True
    assert res_exp["data"]["size_bytes"] == out_step.stat().st_size
    assert res_exp["data"]["bytes"] == res_exp["data"]["size_bytes"]

    # catia_screenshot
    shot = tmp_path / "shot.jpg"
    shot.write_bytes(b"\xff\xd8\xff\xd9" * 5)

    class _FakeViewpoint:
        Zoom = 1.0

    class _FakeViewer:
        Viewpoint3D = _FakeViewpoint()

        def CaptureToFile(self, fmt: int, path: str) -> None:
            shot.write_bytes(b"\xff\xd8\xff\xd9" * 10)

        def Update(self) -> None:
            pass

    fake_viewer = _FakeViewer()
    fake_window = SimpleNamespace(ActiveViewer=fake_viewer, Width=800, Height=600)
    exp_shot = ExportTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_window=fake_window,
        app=SimpleNamespace(ActiveWindow=fake_window),
        active_document=SimpleNamespace(Name="Part1.CATPart"),
        refresh_display=lambda: None,
    ))
    exp_shot._resize_window = lambda window, w, h: None  # type: ignore[method-assign]
    exp_shot._restore_window_size = lambda window, state: None  # type: ignore[method-assign]
    exp_shot._image_size = lambda path: "640x480"  # type: ignore[method-assign]
    res_shot = exp_shot._screenshot(str(shot), width=800, height=600, clean=False)
    assert res_shot["ok"] is True
    sd = res_shot["data"]
    assert sd["width_px"] == 640 and sd["height_px"] == 480
    assert sd["requested_width"] == 800 and sd["requested_height"] == 600
    assert sd["size_matched"] is False
    assert sd["bytes"] == sd["size_bytes"] > 0
    assert sd["cropped"] is False and sd["clean"] is False

    # catia_set_view (retry-once succeeds)
    reads = [
        ([0.0, 0.9, 0.4359], [0.0, -0.4359, 0.9]),
        ([0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    ]
    idx = {"i": 0}

    class _VP:
        ProjectionMode = 0

        def PutSightDirection(self, vec) -> None:
            pass

        def PutUpDirection(self, vec) -> None:
            pass

    class _Vwr:
        Viewpoint3D = _VP()

        def Reframe(self) -> None:
            pass

    exp_view = ExportTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_window=SimpleNamespace(ActiveViewer=_Vwr()),
    ))

    def _next_read(vp):
        val = reads[idx["i"]]
        idx["i"] += 1
        return val

    exp_view._view_directions = _next_read  # type: ignore[method-assign]
    res_view = exp_view.execute("catia_set_view", {"view": "front"})
    vd = res_view["data"]
    assert vd["matched"] is True
    assert vd["retried"] is True
    assert vd["readback_sight"] == [0.0, 1.0, 0.0]
    assert vd["readback_up"] == [0.0, 0.0, 1.0]
    assert vd["sight_angle_deg"] == 0.0
    assert vd["up_angle_deg"] == 0.0


def test_set_view_unreadable_readback_sets_null_data_fields() -> None:
    class _VP:
        ProjectionMode = 1

        def PutSightDirection(self, vec) -> None:
            pass

        def PutUpDirection(self, vec) -> None:
            pass

    class _Vwr:
        Viewpoint3D = _VP()

        def Reframe(self) -> None:
            pass

    exp = ExportTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_window=SimpleNamespace(ActiveViewer=_Vwr()),
    ))
    exp._view_directions = lambda vp: None  # type: ignore[method-assign]
    res = exp.execute("catia_set_view", {"view": "front"})
    vd = res["data"]
    assert vd["matched"] is None
    assert vd["retried"] is False
    assert vd["readback_sight"] is None
    assert vd["readback_up"] is None
    assert vd["sight_angle_deg"] is None
    assert vd["up_angle_deg"] is None


def test_sketch_profile_and_single_add_component_data_contracts() -> None:
    sk = SketcherTools(connection=None)
    sk._ensure_sketch_open = lambda: None  # type: ignore[method-assign]
    sk._draw_line = lambda *a, **k: success_result("catia_sketch_line", "line", modified=True)  # type: ignore[method-assign]
    res_prof = sk._draw_profile([
        {"type": "line", "p1": [0, 0], "p2": [10, 0]},
        {"type": "line", "p1": [10, 0], "p2": [10, 10]},
        {"type": "line", "p1": [10, 10], "p2": [0, 0]},
    ], tolerance=0.05)
    pd = res_prof["data"]
    assert pd["segments"] == 3
    assert pd["lines"] == 3 and pd["arcs"] == 0
    assert pd["closed"] is True
    assert pd["loose_ends"] == 0
    assert pd["widest_gap_mm"] == 0.0
    assert pd["tolerance_mm"] == 0.05
    assert pd["pending_accounted"] is False

    # Single-insert catia_add_component
    product = SimpleNamespace(
        Products=SimpleNamespace(Count=2, Item=lambda i: SimpleNamespace(Name="Bracket.1"))
    )
    asm = AssemblyTools(connection=SimpleNamespace(ensure_connected=lambda: None))
    asm._add_component = lambda path: "Added Bracket.1"  # type: ignore[method-assign]
    asm._require_active_product = lambda: product  # type: ignore[method-assign]
    res_add = asm._add_components("C:/parts/Bracket.CATPart", count=1)
    ad = res_add["data"]
    assert ad["inserted"] == 1 and ad["requested"] == 1
    assert ad["component"] == "Bracket.1"
    assert ad["instances"] == ["Bracket.1"]


def test_planner_chains_sk_data_sketch_name_to_pad_data_outputs() -> None:
    seen: list[tuple[str, dict]] = []

    class _Fake:
        def execute(self, name: str, args: dict):
            seen.append((name, dict(args)))
            if name == "catia_create_sketch":
                return success_result(
                    name,
                    "Created sketch '草图.1' on xy.",
                    data={"sketch_name": "草图.1", "plane": "xy"},
                    modified=True,
                )
            if name == "catia_pad":
                return success_result(
                    name,
                    "Pad created.",
                    data={
                        "feature_name": "凸台.1",
                        "sketch_name": args["sketch_name"],
                        "height": args["height"],
                        "volume_before_mm3": 0.0,
                        "volume_after_mm3": 8000.0,
                        "delta_mm3": 8000.0,
                        "delta_volume_mm3": 8000.0,
                    },
                    modified=True,
                )
            if name == "catia_get_inertia":
                return success_result(
                    name,
                    "Inertia.",
                    data={"volume_mm3": 8000.0, "area_mm2": 2800.0},
                    modified=False,
                )
            raise AssertionError(f"Unexpected {name}")

    fake = _Fake()
    planner = PlannerTools(
        connection=SimpleNamespace(
            ensure_connected=lambda: None,
            app=SimpleNamespace(ActiveDocument=SimpleNamespace(Name="Part1.CATPart")),
        )
    )
    planner.bind({
        "catia_create_sketch": fake,
        "catia_pad": fake,
        "catia_get_inertia": fake,
    })
    planner._snapshot_names = lambda: None
    planner._is_product_document = lambda doc: False
    planner._named_document = lambda name: None

    res = planner.execute(
        "catia_run_plan",
        {
            "steps": [
                {"id": "sk", "tool": "catia_create_sketch", "args": {"plane": "xy"}},
                {
                    "id": "pad",
                    "tool": "catia_pad",
                    "args": {"sketch_name": "$sk.data.sketch_name", "height": 10.0},
                },
            ],
            "auto_save": False,
            "measure": False,
        },
    )
    assert res["ok"] is True, res
    assert seen == [
        ("catia_create_sketch", {"plane": "xy"}),
        ("catia_pad", {"sketch_name": "草图.1", "height": 10.0}),
    ]
    pad_step = res["data"]["steps"][1]
    assert pad_step["metrics"]["feature_name"] == "凸台.1"
    assert pad_step["metrics"]["volume_after_mm3"] == 8000.0
    assert pad_step["metrics"]["delta_volume_mm3"] == 8000.0
