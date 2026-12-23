"""2026-12-22 report: rebuild-broken links, tree order, visibility save state.

What this pins, all offline:

* issue 2 · `catia_replace_component` gains a `file_path_map` mode that finds
  every broken instance itself, matches it to a key (instance name, part stem
  or part number), repairs the matches in ONE call and reports unmatched ones
  by name. `_replace_one` now knows its tree index before and after and both
  replies say when the order changed (measured B30 2026-12-18: replacing the
  first of [A, B] gives [B, A] - and palette colours are handed out in tree
  order).
* issue 3 · `catia_set_visibility(kind='construction')` records the documents it
  changed in `conn.visibility_dirty`; `run_plan`'s save step and `.saved`
  assertion treat a pending visibility change as unsaved even when
  Document.Saved still reads True, and `catia_save_document` clears the entry
  on success.
"""
from __future__ import annotations

import inspect
import json
from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.planner import PlannerTools

POSE = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 10.0, 20.0, 30.0]


# ── replace fakes (same shape as test_reported_issues_2026_11_21_v0494) ───
class _Ref:
    def __init__(self, path):
        self.Parent = SimpleNamespace(FullName=path)


class _BrokenRef:
    @property
    def Parent(self):
        raise RuntimeError("its ReferenceProduct.Parent could not be read")


def _component(name, path):
    return SimpleNamespace(Name=name, PartNumber=name.rsplit(".", 1)[0],
                           Position=SimpleNamespace(),
                           ReferenceProduct=_Ref(path))


class _Broken:
    def __init__(self, name):
        self.Name = name
        self.Position = SimpleNamespace()
        self.ReferenceProduct = _BrokenRef()

    @property
    def PartNumber(self):
        raise RuntimeError("方法 PartNumber 失败")


class _Products:
    def __init__(self, components):
        self.items = list(components)
        self.Count = len(self.items)
        self.added = 0

    def Item(self, index):
        if isinstance(index, int):
            return self.items[index - 1]
        for item in self.items:
            if str(item.Name) == str(index):
                return item
        raise KeyError(index)

    def AddComponent(self, path):
        self.added += 1
        component = _component(f"NEW.{self.added}", path)
        self.items.append(component)
        self.Count = len(self.items)
        return component

    def Remove(self, node):
        self.items.remove(node)
        self.Count = len(self.items)


def _tools(products):
    product = SimpleNamespace(Products=products, Name="ASM")
    doc = SimpleNamespace(
        Name="ASM.CATProduct",
        Selection=SimpleNamespace(Clear=lambda: None, Add=lambda node: None))
    conn = SimpleNamespace(
        active_document=doc, ensure_connected=lambda: None,
        refresh_display=lambda: None, get_active_product=lambda: product,
        product_of=lambda document: product,
        part_of=lambda document: (_ for _ in ()).throw(RuntimeError("not a part")))
    tools = AssemblyTools(conn)
    tools._position_components = lambda position: list(POSE)
    tools._add_component = lambda path: products.AddComponent(path)
    tools._set_component_transform = lambda args: "posed"
    return tools


def _file(tmp_path, name="P05.CATPart"):
    path = tmp_path / name
    path.write_text("x", encoding="utf-8")
    return str(path)


# ── issue 2: tree order note ──────────────────────────────────────────────
def test_replacing_a_non_last_component_reports_the_order_change(tmp_path):
    path = _file(tmp_path)
    products = _Products([_component("A.1", path), _component("B.1", path),
                          _component("C.1", path)])
    tools = _tools(products)

    reply = tools.execute("catia_replace_component", {
        "component_name": "A.1", "file_path": path, "keep_name": True})

    assert "TREE ORDER CHANGED" in reply["message"]
    assert "catia_colorize_assembly" in reply["message"]
    # It really moved: A is now last (measured order with the same fake).
    assert [c.Name for c in products.items] == ["B.1", "C.1", "A.1"]


def test_replacing_the_last_component_does_not_claim_an_order_change(tmp_path):
    path = _file(tmp_path)
    products = _Products([_component("A.1", path), _component("B.1", path)])
    tools = _tools(products)

    reply = tools.execute("catia_replace_component", {
        "component_name": "B.1", "file_path": path, "keep_name": True})

    assert "TREE ORDER CHANGED" not in reply["message"]
    assert [c.Name for c in products.items] == ["A.1", "B.1"]


def test_batch_reply_carries_the_tree_order_flag(tmp_path):
    path = _file(tmp_path)
    products = _Products([_component("A.1", path), _component("B.1", path)])
    tools = _tools(products)

    reply = tools.execute("catia_replace_component", {
        "component_name": ["A.1"], "file_path": path, "keep_name": True})["data"]
    assert reply["tree_order_changed"] is True
    assert reply["components"][0]["tree_index_before"] == 1
    assert reply["components"][0]["tree_index_after"] == 2
    assert "TREE ORDER CHANGED" in reply["note"]


# ── issue 2: file_path_map repair ─────────────────────────────────────────
def test_file_path_map_repairs_broken_instances_of_two_parts_in_one_call(tmp_path):
    path_a = _file(tmp_path, "P01_Base.CATPart")
    path_b = _file(tmp_path, "P02_Lid.CATPart")
    products = _Products([_Broken("P01_Base.1"), _component("P03_ok.1", path_a),
                          _Broken("P02_Lid.1")])
    tools = _tools(products)

    reply = tools.execute("catia_replace_component", {
        "file_path_map": {"P01_Base": path_a, "P02_Lid.1": path_b},
        "keep_name": True})["data"]

    assert reply["broken_before"] == 2
    assert reply["repaired"] == 2
    assert reply["unmatched"] == []
    assert reply["remaining_broken"] == []
    assert {c["component"] for c in reply["components"]} == {"P01_Base.1", "P02_Lid.1"}
    assert all(c["name_kept"] for c in reply["components"])
    # every instance resolves its reference again
    for comp in products.items:
        assert comp.ReferenceProduct.Parent is not None


def test_file_path_map_reports_unmatched_broken_instances_by_name(tmp_path):
    path_a = _file(tmp_path, "P01_Base.CATPart")
    products = _Products([_Broken("P01_Base.1"), _Broken("P09_Mystery.1")])
    tools = _tools(products)

    reply = tools.execute("catia_replace_component", {
        "file_path_map": {"P01_Base": path_a}, "keep_name": True})["data"]

    assert reply["repaired"] == 1
    assert reply["unmatched"] == ["P09_Mystery.1"]
    assert "P09_Mystery.1" in reply["remaining_broken"]
    assert "UNMATCHED" in reply["note"]


def test_file_path_map_checks_every_path_before_any_change(tmp_path):
    path_a = _file(tmp_path, "P01_Base.CATPart")
    products = _Products([_Broken("P01_Base.1")])
    tools = _tools(products)

    with pytest.raises(ArgumentRejected) as caught:
        tools.execute("catia_replace_component", {
            "file_path_map": {"P01_Base": path_a,
                              "P02": str(tmp_path / "nope.CATPart")}})
    assert "No file at" in str(caught.value)
    assert products.added == 0
    assert products.items[0].Name == "P01_Base.1"


def test_file_path_map_refuses_to_be_mixed_with_component_name(tmp_path):
    path = _file(tmp_path)
    tools = _tools(_Products([]))
    with pytest.raises(ArgumentRejected) as caught:
        tools.execute("catia_replace_component", {
            "file_path_map": {"A": path}, "component_name": "A.1"})
    assert "repair-all mode" in str(caught.value)


def test_file_path_map_with_no_broken_instance_changes_nothing(tmp_path):
    path = _file(tmp_path)
    products = _Products([_component("A.1", path)])
    tools = _tools(products)

    reply = tools.execute("catia_replace_component", {
        "file_path_map": {"A": path}})["data"]
    assert reply["broken_before"] == 0
    assert reply["repaired"] == 0
    assert products.added == 0


def test_file_path_map_is_in_the_schema_and_new_part_warns_about_overwrite():
    tool = [d for d in AssemblyTools(None).get_tool_definitions()
            if d["name"] == "catia_replace_component"][0]
    assert "file_path_map" in tool["inputSchema"]["properties"]
    assert not tool["inputSchema"].get("required")

    tool = [d for d in DocumentTools(None).get_tool_definitions()
            if d["name"] == "catia_new_part"][0]
    overwrite = tool["inputSchema"]["properties"]["overwrite"]["description"]
    assert "BREAKS ITS INSTANCES" in overwrite
    assert "file_path_map" in overwrite


# ── issue 3: visibility pending save ──────────────────────────────────────
class _Selection:
    def __init__(self):
        self.current = None
        self.shown = {}

    def Clear(self):
        self.current = None

    def Add(self, node):
        self.current = node

    @property
    def VisProperties(self):
        return self

    def SetShow(self, value):
        self.shown[id(self.current)] = value


def _collection(items):
    def item(key):
        if isinstance(key, int):
            return items[key - 1]
        for candidate in items:
            if str(getattr(candidate, "Name", "")) == key:
                return candidate
        raise KeyError(key)
    return SimpleNamespace(Count=len(items), Item=item)


def _sketch(name):
    return SimpleNamespace(Name=name)


def _part(name, sketches=()):
    body = SimpleNamespace(Name="零件几何体", Sketches=_collection(list(sketches)),
                           Shapes=_collection([]))
    return SimpleNamespace(
        Bodies=_collection([body]), HybridBodies=_collection([]),
        OriginElements=SimpleNamespace(PlaneXY=_sketch("PlaneXY"),
                                       PlaneYZ=_sketch("PlaneYZ"),
                                       PlaneZX=_sketch("PlaneZX")))


def _doc(name, kind="Part", selection=None):
    return SimpleNamespace(Name=name, Selection=selection or _Selection(),
                           Type=kind)


def _product_tree(*children):
    items = []
    for doc, nested in children:
        items.append(SimpleNamespace(
            ReferenceProduct=SimpleNamespace(Parent=doc),
            Products=nested.Products if nested is not None else _collection([])))
    return SimpleNamespace(Products=_collection(items))


def _visibility_tools(active_doc, parts_by_doc, products_by_doc):
    tools = PartDesignTools(connection=None)

    def part_of(doc):
        if doc.Name in parts_by_doc:
            return parts_by_doc[doc.Name]
        raise RuntimeError("not a part")

    def product_of(doc):
        if doc.Name in products_by_doc:
            return products_by_doc[doc.Name]
        raise RuntimeError("not a product")

    tools.conn = SimpleNamespace(
        active_document=active_doc, part_of=part_of, product_of=product_of,
        ensure_connected=lambda: None, refresh_display=lambda: None)
    return tools


def test_hiding_construction_marks_each_part_visibility_unsaved():
    base_doc = _doc("P01.CATPart")
    arm_doc = _doc("P02.CATPart")
    asm_doc = _doc("ASM.CATProduct", kind="Product")
    product = _product_tree((base_doc, None), (arm_doc, None))
    tools = _visibility_tools(
        asm_doc,
        {"P01.CATPart": _part("P01", [_sketch("草图.1")]),
         "P02.CATPart": _part("P02", [_sketch("草图.2")])},
        {"ASM.CATProduct": product})

    reply = tools._set_visibility_kind("construction", False)

    assert tools.conn.visibility_dirty == {"P01.CATPart", "P02.CATPart"}
    assert "Visibility pending save for:" in reply
    assert "Document.Saved still reads True" in reply


def test_single_part_hide_says_how_to_save_it():
    doc = _doc("P01.CATPart")
    tools = _visibility_tools(doc, {"P01.CATPart": _part("P01", [_sketch("草图.1")])},
                              {})
    reply = tools._set_visibility_kind("construction", False)
    assert tools.conn.visibility_dirty == {"P01.CATPart"}
    assert "catia_save_document(document='P01.CATPart')" in reply


class _Doc1:
    def __init__(self, name, path, saved=True):
        self.Name = name
        self.FullName = path or ""
        self.Saved = saved


def _planner(docs, saved_paths):
    planner = PlannerTools(SimpleNamespace(app=None))

    class _Saver:
        @staticmethod
        def execute(tool, arguments):
            saved_paths.append(arguments["document"])
            docs[arguments["document"]].Saved = True
            return "saved"

    planner.bind({"catia_save_document": _Saver()})
    planner._named_document = lambda name: docs[name]
    return planner


def test_run_plan_save_step_writes_visibility_only_changes(tmp_path):
    path = str(tmp_path / "P6.CATPart")
    open(path, "wb").write(b"x")
    docs = {"P6.CATPart": _Doc1("P6.CATPart", path, saved=True)}
    planner = _planner(docs, [])
    planner.conn.visibility_dirty = {"P6.CATPart"}

    report = planner._save_touched(["P6.CATPart"], auto_save=True, failed=False)

    assert report["status"] == "all_saved"
    assert report["documents"][0]["state"] == "saved"
    assert report["documents"][0]["visibility_changed"] is True


def test_saved_assertion_sees_a_pending_visibility_change(tmp_path):
    path = str(tmp_path / "P6.CATPart")
    open(path, "wb").write(b"x")
    docs = {"P6.CATPart": _Doc1("P6.CATPart", path, saved=True)}
    planner = _planner(docs, [])
    planner.conn.visibility_dirty = {"P6.CATPart"}

    state, note = planner._saved_state("P6.CATPart")
    assert state is False
    assert "visibility" in note.lower()


def test_save_document_clears_the_pending_visibility_entry():
    conn = SimpleNamespace(visibility_dirty={"P6.CATPart", "P7.CATPart"},
                           active_document=SimpleNamespace(Name="P6.CATPart"))
    tools = DocumentTools(conn)
    tools._clear_visibility_dirty("P6.CATPart")
    assert conn.visibility_dirty == {"P7.CATPart"}
    # every successful return of _save_document calls it
    src = inspect.getsource(DocumentTools._save_document)
    assert src.count("_clear_visibility_dirty(") == 5
