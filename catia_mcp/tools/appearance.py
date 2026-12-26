"""Colour: per instance in an assembly, per tree node in a part.

This module exists because a picture is the only quick way to check an assembly
built from a text description, and until 0.3.79 nothing here could colour
anything: ``catia_set_visibility`` drove ``Selection.VisProperties`` for the SHOW
flag and left the other half of the interface alone, so every part came out the
same CATIA grey and "which of these 70 instances is the frame" had to be answered
in the tree.

The four measured facts those tools rest on - the four-argument
``SetRealColor``, the RGB sitting in the last three slots of ``GetRealColor``'s
return, the uncoloured default not being white, and the Part node not being a
colour target - are documented in :mod:`catia_mcp.colours`, which is also what
``catia_list_components`` uses. They live there ONCE on purpose.

What this module decides, and what it does not:

* ``catia_colorize_assembly`` colours by PART by default (instances of one part
  share a colour, which is what "colour by part" means) and by instance on
  request. It never wraps the palette around: two parts of one colour is the one
  outcome this tool must not produce, so colours past the palette are generated.
* ``catia_set_color`` sets one target. In an assembly that is an **instance**
  colour (stored in the CATProduct, the .CATPart untouched); in a part it is a
  **part** colour (stored in the CATPart, inherited by every feature inside the
  body). The reply states which, because the difference is the whole reason the
  two exist.
* ``catia_get_color`` reports what is DISPLAYED. It says when a value matches the
  uncoloured default, and never claims that nobody set it.
"""
from __future__ import annotations

import re
from typing import Any

from catia_mcp.colours import (
    PALETTE,
    UNCOLOURED,
    UNCOLOURED_INSTANCE,
    apply_colour,
    generated_colour,
    hex_of,
    is_default,
    parse_colour,
    read_rgb,
    uncoloured_note,
)
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import (
    ArgumentRejected,
    PreconditionRejected,
    operation_result,
    success_result,
)
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.part_design import PartDesignTools

MAX_LINES = 40


class AppearanceTools:
    """Colour tools: an assembly's instances, a part's tree nodes."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    # ── registration ──────────────────────────────────────────────────────
    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_colorize_assembly",
                "description": (
                    "Give each DISTINCT part in the active assembly its own colour, "
                    "so a screenshot shows what the tree only spells out. One colour "
                    "per part number by default: the instances of one part share a "
                    "colour, which is what 'colour by part' means. 'per_instance=true' "
                    "gives every instance its own colour instead (useful to tell "
                    "identical instances apart). The colours are INSTANCE colours: "
                    "they live in the CATProduct, the .CATPart files are not touched, "
                    "and they survive save + reopen (measured on V5-6R2020 B30). Every "
                    "colour is read back and any mismatch is reported. Colours never "
                    "wrap around: past the palette they are generated, so two parts "
                    "cannot end up the same colour. The active document must be a "
                    "Product - a part uses catia_set_color. Returns the mapping."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "per_instance": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Colour each instance separately instead of each part. "
                                "Default false: instances of the same part share one "
                                "colour."
                            ),
                        },
                        "palette": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Hex colours in tree order, e.g. "
                                "['#FF0000', '#00A0FF']. Default: a 12-colour palette "
                                "chosen for contrast on a shaded solid. If there are "
                                "more parts than entries, the rest are generated "
                                "(distinct hues) and the reply says how many."
                            ),
                        },
                        "part_numbers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Only colour these part numbers (or instance names). "
                                "Omitted = every component at the top level."
                            ),
                        },
                        "structured": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Return the operation envelope instead of the text "
                                "reply: data.mapping[] carries one record per group "
                                "(part_number in the caller's capitalisation, colour, "
                                "rgb, instances[], previous_colour = null when there "
                                "was nothing to overwrite, previous_was_default), plus "
                                "generated / were_at_default / were_coloured / failed. "
                                "Default false: the text reply is unchanged."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_set_color",
                "description": (
                    "Set the colour of one component in an assembly, or of one tree "
                    "node / the whole solid in a part.\n"
                    "In a PRODUCT: 'target' is a component - its name, its 1-based "
                    "index, or {\"part_number\": \"P01_motor\", \"occurrence\": 2}. The "
                    "colour is set on that INSTANCE and lives in the CATProduct, so "
                    "the other instances and the .CATPart are unchanged; "
                    "'all_instances=true' colours every instance of the same part.\n"
                    "In a PART: 'target' is a tree node name (body, feature, sketch, "
                    "geometrical set - the same names catia_set_visibility takes), or "
                    "omitted to mean the solid itself. Stored in the CATPart, and every "
                    "feature inside the body inherits it. A geometrical set colours "
                    "its contents too, because a set's colour does not reach them "
                    "(each element carries its own). 'Face.N' is refused on purpose: "
                    "measured on B30 2026-11-16, colouring a face turns the whole "
                    "solid, so a local finish needs its own body (or its own part in "
                    "an assembly), not a face target.\n"
                    "The colour is read back and the reply reports the measured value. "
                    "Nothing is saved: call catia_save_document."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": ["string", "object"],
                            "description": (
                                "Product: a component name, its 1-based index as a "
                                "string, or {\"part_number\": ..., \"occurrence\": n}. "
                                "Part: a tree node name. 'Face.N' (the names "
                                "catia_list_faces reports) is RECOGNISED AND "
                                "REFUSED: measured on B30 2026-11-16, colouring one "
                                "face turns the WHOLE solid that colour, so a face "
                                "colour cannot express a local finish - give the "
                                "region its own body or its own part instead. Omit "
                                "in a part to colour the whole solid (every body)."
                            ),
                        },
                        "color": {
                            "type": ["string", "array"],
                            "description": (
                                "'#RRGGBB', a colour name (red, green, grey, ...), "
                                "[r, g, b], or \"r,g,b\". The refusal lists the names."
                            ),
                        },
                        "all_instances": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Product only: colour every instance of the same part, "
                                "not just the one named. Ignored in a part document."
                            ),
                        },
                        "transparency": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 100,
                            "description": (
                                "Optional: 0 = opaque, 100 = fully transparent. "
                                "Written through VisProperties.SetRealOpacity "
                                "(measured on B30 2026-12-23: SetRealOpacity(128, 1) "
                                "reads back (0, 128), default (0, 255); the type "
                                "library has NO SetTransparency - the member is "
                                "SetRealOpacity / GetRealOpacity). Applied to the "
                                "same target(s) as the colour and read back in the "
                                "reply."
                            ),
                        },
                    },
                    "required": ["color"],
                },
            },
            {
                "name": "catia_get_color",
                "description": (
                    "Read back the colour of the components in the active assembly, or "
                    "of the solid / one tree node in the active part. Answers hex and "
                    "RGB per target, and flags a value that matches this build's "
                    "uncoloured default (measured (210, 210, 255) on B30) - which is "
                    "evidence, not proof: the interface reports the DISPLAYED colour, "
                    "so a part someone set to that exact value reads the same way. Use "
                    "it to check what catia_colorize_assembly did, or to find the one "
                    "instance whose colour did not take."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": ["string", "object"],
                            "description": (
                                "Product: a component name/index/{part_number, "
                                "occurrence}. Part: a tree node name. Omit to read all "
                                "components (product) or every body (part)."
                            ),
                        },
                        "structured": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Accepted for compatibility and IGNORED. This tool "
                                "has always answered in one shape and never had a "
                                "`structured` argument - checked across v0.3.138 to "
                                "v0.3.146, the schema only ever held `target`. A "
                                "2026-11-18 report hit a client-side \"must NOT have "
                                "additional properties\" on it, so passing it no "
                                "longer fails. The write side is "
                                "catia_colorize_assembly, which does have one."
                            ),
                        },
                    },
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_colorize_assembly":
                return self._colorize_assembly(arguments)
            case "catia_set_color":
                return self._set_color(arguments)
            case "catia_get_color":
                return self._get_color(arguments)
            case _:
                raise ArgumentRejected(f"Unknown appearance tool: {tool_name}")

    # ── plumbing ──────────────────────────────────────────────────────────
    def _tree(self) -> tuple[str, Any]:
        """``("part", Part)`` or ``("product", Product)`` for the active document."""
        doc = self.conn.active_document
        try:
            return "part", self.conn.part_of(doc)
        except Exception:  # noqa: BLE001 - not a part; a product is the other case
            pass
        try:
            return "product", self.conn.product_of(doc)
        except Exception as error:  # noqa: BLE001
            raise PreconditionRejected(
                f"'{getattr(doc, 'Name', '?')}' is neither a Part nor a Product, so it "
                "has no tree to colour. Open a part or an assembly first (the call "
                "changed nothing)."
            ) from error

    @staticmethod
    def _mismatch(rgb: tuple[int, int, int],
                  back: tuple[int, int, int] | None) -> str:
        if back is None:
            return ", but the read-back failed"
        if back != rgb:
            return (f", but it reads back {hex_of(back)} = {back} - CATIA did not take "
                    "the value")
        return f", read back {hex_of(back)}"

    @staticmethod
    def _part_label(component: Any) -> str:
        """The part as the caller spells it: ``P01``, not ``p01``.

        ``_part_key`` casefolds for grouping, and 0.3.79 printed that key - so the
        reply listed `p01/p02` while the tree, the part number and every other
        tool said `P01` (reported 2026-11-08, P2-2: string matching across the two
        spellings fails).
        """
        try:
            number = str(component.PartNumber)
        except Exception:  # noqa: BLE001 - a dead link still has a name
            number = ""
        if number:
            return number
        return str(component.Name).rsplit(".", 1)[0]

    @staticmethod
    def _part_key(component: Any) -> str:
        """The part a component instantiates: part number, else the name's stem."""
        try:
            number = str(component.PartNumber)
        except Exception:  # noqa: BLE001 - a dead link still matches by name
            number = ""
        if number:
            return number.casefold()
        return str(component.Name).rsplit(".", 1)[0].casefold()

    def _siblings(self, product: Any, component: Any) -> list[str]:
        wanted = self._part_key(component)
        found = []
        try:
            count = int(product.Products.Count)
        except Exception:  # noqa: BLE001
            return found
        for index in range(1, count + 1):
            other = product.Products.Item(index)
            if str(other.Name) == str(component.Name):
                continue
            if self._part_key(other) == wanted:
                found.append(str(other.Name))
        return found

    # ── catia_set_color ───────────────────────────────────────────────────
    def _set_color(self, args: dict[str, Any]) -> str:
        # BEFORE the connection: whether a face can carry its own colour is a
        # fact about this build, not about this document, so a caller who typed
        # 'Face.1' should hear it without a CATIA session being opened (the
        # ordering rule 0.3.127 learned from _open_document).
        target = args.get("target")
        if isinstance(target, str):
            face = self._face_index(target)
            if face is not None:
                self._refuse_face_colour(face)
        self.conn.ensure_connected()
        rgb = parse_colour(args.get("color"))
        all_instances = bool(args.get("all_instances", False))
        # 0.3.203 (2026-12-23 report C1): optional transparency 0..100. CATIA
        # stores OPACITY (255 opaque, 0 clear) and the VisPropertySet type library
        # member is SetRealOpacity / GetRealOpacity - there is no SetTransparency.
        raw_transparency = args.get("transparency")
        opacity: int | None = None
        if raw_transparency is not None:
            try:
                transparency_value = float(raw_transparency)
            except (TypeError, ValueError):
                raise ArgumentRejected(
                    f"transparency={raw_transparency!r} is not a number; use 0 "
                    "(opaque) to 100 (fully transparent). Nothing was coloured."
                    ) from None
            if not 0.0 <= transparency_value <= 100.0:
                raise ArgumentRejected(
                    f"transparency={transparency_value:g} is outside 0..100: "
                    "0 is opaque, 100 is fully transparent. Nothing was coloured."
                    )
            opacity = int(round((100.0 - transparency_value) * 255.0 / 100.0))
        kind, tree = self._tree()
        doc = self.conn.active_document
        doc_name = str(getattr(doc, "Name", "?"))

        if kind == "product":
            msg = (self._set_component_colour(tree, doc, doc_name, target, rgb,
                                              all_instances, opacity)
                   + self._flush_display(doc))
            return success_result(
                "catia_set_color",
                msg,
                data={
                    "document": doc_name,
                    "scope": "product",
                    "target": target,
                    "color": hex_of(rgb),
                    "rgb": list(rgb),
                    "all_instances": all_instances,
                    "opacity": opacity,
                },
                modified=True,
            )
        note = ""
        if all_instances:
            note = (" 'all_instances' means nothing in a part document and was "
                    "ignored.")
        msg = (self._set_part_colour(tree, doc, doc_name, target, rgb, opacity)
               + note + self._flush_display(doc))
        return success_result(
            "catia_set_color",
            msg,
            data={
                "document": doc_name,
                "scope": "part",
                "target": target,
                "color": hex_of(rgb),
                "rgb": list(rgb),
                "all_instances": all_instances,
                "opacity": opacity,
            },
            modified=True,
        )

    @staticmethod
    def _opacity_note(selection: Any, node: Any, opacity: int) -> str:
        """Write opacity on the selected node and report what CATIA read back."""
        try:
            selection.Clear()
            selection.Add(node)
            selection.VisProperties.SetRealOpacity(int(opacity), 1)
            back = selection.VisProperties.GetRealOpacity()
        except Exception as error:  # noqa: BLE001 - reported, not fatal
            return (f" (opacity could not be set: "
                    f"{str(error).splitlines()[0][:80]})")
        if isinstance(back, (tuple, list)):
            back = back[-1] if back else None
        try:
            read_back = int(back)
        except (TypeError, ValueError):
            read_back = None
        if read_back is None:
            return " (transparency written, read-back unavailable)"
        transparency = round((255 - read_back) / 255.0 * 100.0, 1)
        if read_back != int(opacity):
            return (f" [transparency NOT taken: asked opacity {opacity}, read "
                    f"back {read_back} -> {transparency:g}%]")
        return f" [transparency {transparency:g}% (opacity {read_back}/255)]"

    def _set_component_colour(self, product: Any, doc: Any, doc_name: str,
                              target: Any, rgb: tuple[int, int, int],
                              all_instances: bool,
                              opacity: int | None = None) -> str:
        if target is None:
            available = [str(product.Products.Item(i).Name)
                         for i in range(1, int(product.Products.Count) + 1)]
            raise ArgumentRejected(
                "A product document needs 'target' - which component to colour. "
                f"Available: {available or '[] (the assembly is empty)'}. To colour "
                "every part at once use catia_colorize_assembly."
            )
        component = AssemblyTools._resolve_component(product, target)
        selection = doc.Selection

        painted: list[str] = []
        try:
            if all_instances:
                wanted = self._part_key(component)
                for index in range(1, int(product.Products.Count) + 1):
                    other = product.Products.Item(index)
                    if self._part_key(other) == wanted:
                        back = apply_colour(selection, other, rgb)
                        extra = (self._opacity_note(selection, other, opacity)
                                 if opacity is not None else "")
                        painted.append(
                            f"{other.Name}{self._mismatch(rgb, back)}{extra}")
            else:
                back = apply_colour(selection, component, rgb)
                extra = (self._opacity_note(selection, component, opacity)
                         if opacity is not None else "")
                painted.append(
                    f"{component.Name}{self._mismatch(rgb, back)}{extra}")
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001 - a selection left behind
                pass

        head = (f"Colour {hex_of(rgb)} = {rgb} set on "
                + ("every instance of " if all_instances else "")
                + f"'{component.Name}' in '{doc_name}'.")
        siblings = [] if all_instances else self._siblings(product, component)
        scope = (
            " This is an INSTANCE colour: it lives in the CATProduct, so the .CATPart "
            "file is unchanged"
            + ("" if not siblings
               else f" and the other {len(siblings)} instance(s) of the same part "
                    f"({', '.join(siblings)}) keep their own")
            + "."
        )
        return (head + scope + "\n  " + "\n  ".join(painted)
                + "\nNot saved yet: call catia_save_document.")

    def _set_part_colour(self, part: Any, doc: Any, doc_name: str,
                         target: Any, rgb: tuple[int, int, int],
                         opacity: int | None = None) -> str:
        selection = doc.Selection
        if target is None:
            bodies = [part.Bodies.Item(index)
                      for index in range(1, int(part.Bodies.Count) + 1)]
            if not bodies:
                raise PreconditionRejected(
                    f"'{doc_name}' holds no body, so there is no solid to colour. "
                    "Build a feature first (the call changed nothing)."
                )
            lines = []
            try:
                for body in bodies:
                    back = apply_colour(selection, body, rgb)
                    extra = (self._opacity_note(selection, body, opacity)
                             if opacity is not None else "")
                    lines.append(f"'{body.Name}'{self._mismatch(rgb, back)}{extra}")
            finally:
                try:
                    selection.Clear()
                except Exception:  # noqa: BLE001
                    pass
            return (f"Colour {hex_of(rgb)} = {rgb} set on {len(bodies)} body(ies) of "
                    f"'{doc_name}', the whole solid.\n  " + "\n  ".join(lines)
                    + "\nNot saved yet: call catia_save_document.")

        name = str(target)
        node, where, parent_set = PartDesignTools._find_tree_node(part, name)
        if node is None:
            raise ArgumentRejected(
                f"No tree node named '{name}' in '{doc_name}'. Use catia_list_bodies, "
                "catia_list_features or catia_gsd_list_elements to see the names."
            )
        # EVERY node with this name, not the one Item() returned: a part can hold
        # several (P04 of the 2026-11-06 build holds four 'Datum_frame'), and
        # colouring one while the reply says "coloured" is the defect this server
        # withdrew for hiding in 0.3.74.
        nodes = PartDesignTools._nodes_named(part, name) or [node]
        lines = []
        contents = 0
        try:
            for each in nodes:
                back = apply_colour(selection, each, rgb)
                extra = (self._opacity_note(selection, each, opacity)
                         if opacity is not None else "")
                lines.append(f"'{name}'{self._mismatch(rgb, back)}{extra}")
            # A set's colour does not reach its contents - each element carries
            # its own, exactly like visibility. Descend (bounded), so "the set is
            # grey" is true of what is inside it too.
            if where in ("geometrical set", "hybrid body"):
                def colour_child(child: Any) -> Any:
                    back = apply_colour(selection, child, rgb)
                    if opacity is not None:
                        self._opacity_note(selection, child, opacity)
                    return back
                contents = PartDesignTools._hide_set_contents(
                    node, colour_child, depth=0)
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001
                pass

        extra = f" and {contents} element(s) inside it" if contents else ""
        if len(nodes) > 1:
            extra += f" (and {len(nodes) - 1} other node(s) carrying that name)"
        where_text = where + (f" in '{parent_set}'" if parent_set else "")
        return (f"Colour {hex_of(rgb)} = {rgb} set on '{name}' ({where_text}) in "
                f"'{doc_name}'{extra}.\n  " + "\n  ".join(lines)
                + "\nNot saved yet: call catia_save_document.")

    # ── one face ──────────────────────────────────────────────────────────
    _FACE_PATTERN = re.compile(r"^face[._ ]?(\d+)$", re.IGNORECASE)

    @classmethod
    def _face_index(cls, name: str) -> int | None:
        """``1`` for 'Face.1' / 'face 1' / 'FACE_1', else None.

        Deliberately narrow: a tree node that merely starts with 'Face' is not a
        face, and guessing would colour something nobody asked for.
        """
        match = cls._FACE_PATTERN.match(str(name).strip())
        return int(match.group(1)) if match else None

    @staticmethod
    def _refuse_face_colour(index: int, document: str = "") -> None:
        """REFUSE a face colour, with the measurement that makes it a refusal.

        The 2026-11-15 report (C5) asked for the silver charging ring and the
        black speaker mesh. A first implementation here honoured ``Face.N``: it
        resolved the face, called ``VisProperties.SetRealColor`` and read the
        value straight back. Everything about that was wrong, and one B30 session
        on 2026-11-16 says so in four steps on a single 20x20x10 box:

          set 'Face.1' red ....... the capture turns red - 122516 red pixels,
                                   i.e. THE WHOLE SOLID, not one 400 mm2 face
          set 'Face.2' green ..... the capture turns green and red goes back to 0
                                   - the first face did not keep its own colour
          set 'Face.3' blue ...... the capture does not change at all
          set the BODY white ..... 'Face.1' reads (32, 32, 200), the value of the
                                   last FACE write, while catia_get_color on the
                                   body still says #D2D2FF

        So the colour is stored on the solid's display properties and not on the
        face: writing a face reference writes the body, reading any face returns
        whatever was written last, and the read-back that looked like proof was
        reading the body. A tool that accepted ``Face.N`` would tell a caller his
        ring is silver while the whole part changed colour - worse than the
        refusal he reported, because he would not look again.

        What DOES express a local finish: build the region that needs its own
        colour as its own body (or its own part in an assembly) and colour THAT -
        by body in a part, by instance in a product, both measured.
        """
        where = f" in '{document}'" if document else ""
        raise ArgumentRejected(
            f"Face.{index}{where} is not a colour target that works on this build, "
            "so nothing was coloured. Measured on B30 2026-11-16 on a 20x20x10 pad: "
            "setting Face.1 red turned the WHOLE solid red (122516 pixels of the "
            "capture), setting Face.2 green turned the whole solid green, setting "
            "Face.3 blue changed nothing, and the body's own colour stayed #D2D2FF "
            "throughout - so the value is stored on the solid's display properties, "
            "not on the face, and reading any face back returns whatever was written "
            "last. A face colour would report a local finish that does not exist. "
            "What does work: give the region its own BODY and colour the body "
            "(catia_set_color(target='<body name>')), or split it into its own part "
            "in an assembly and colour that INSTANCE. To colour this solid as a "
            "whole, call catia_set_color(color=...) with no target.",
            code="FACE_COLOUR_UNAVAILABLE", stage="validate",
            data={"face": index, "document": document,
                  "measured": "the whole solid changes colour, not the face",
                  "alternative": "own body, or own part in an assembly"})

    def _flush_display(self, doc: Any) -> str:
        """Make a colour that was written actually appear, and say if it did not.

        A colour is a DISPLAY property, and this build does not repaint on write.
        Measured on B30 2026-11-16, one 20x20x10 pad, counting red pixels in the
        viewer's own capture after each step:

          set the body red, capture straight away ....... red = 0
          then refresh_display() and capture ............ red = 0
          then part.Update() and capture ................ red = 122516

        So every ``catia_set_color`` reply before 0.3.138 read the value back and
        reported it, while the picture stayed grey until some other operation
        happened to update the part - and the 2026-11-15 report's "整件上色可用"
        came from a session that had built features after colouring. The read-back
        was never the evidence; the pixels were.
        """
        try:
            part = self.conn.part_of(doc)
        except Exception:  # noqa: BLE001 - an assembly has no part to update
            try:
                self.conn.refresh_display()
                return ""
            except Exception:  # noqa: BLE001 - the colour is stored either way
                return ""
        try:
            part.Update()
            return ""
        except Exception as error:  # noqa: BLE001 - report it, do not hide it
            return (" [the colour is stored, but the part would not update, so the "
                    "window may still show the old colour: "
                    + str(error).splitlines()[0][:80] + "]")

    # ── catia_colorize_assembly ───────────────────────────────────────────
    def _colorize_assembly(self, args: dict[str, Any]) -> str | dict[str, Any]:
        self.conn.ensure_connected()
        per_instance = bool(args.get("per_instance", False))
        structured = bool(args.get("structured", False))
        raw_palette = list(args.get("palette") or PALETTE)
        wanted = [str(name).strip().casefold()
                  for name in (args.get("part_numbers") or []) if str(name).strip()]

        kind, product = self._tree()
        doc = self.conn.active_document
        doc_name = str(getattr(doc, "Name", "?"))
        if kind != "product":
            raise PreconditionRejected(
                f"The active document '{doc_name}' is a Part, not an assembly, so "
                "there are no components to colour by part. Use catia_set_color for a "
                "part (the call changed nothing)."
            )
        products = product.Products
        count = int(products.Count)
        if count == 0:
            raise PreconditionRejected(
                f"'{doc_name}' holds no component, so there is nothing to colour. "
                "Insert one first (catia_add_component) - nothing was changed."
            )

        components = [products.Item(index) for index in range(1, count + 1)]
        if wanted:
            components = [component for component in components
                          if self._part_key(component) in wanted
                          or str(component.Name).casefold() in wanted]
            if not components:
                available = [str(products.Item(i).Name) for i in range(1, count + 1)]
                raise ArgumentRejected(
                    "None of the requested part number(s) "
                    f"{args.get('part_numbers')} is in '{doc_name}'. "
                    f"Available: {available}"
                )

        # Group in tree order: one group per part, or one per instance.
        groups: dict[str, list[Any]] = {}
        for component in components:
            key = str(component.Name) if per_instance else self._part_key(component)
            groups.setdefault(key, []).append(component)

        colours: list[tuple[int, int, int]] = []
        for index in range(len(groups)):
            colours.append(parse_colour(raw_palette[index]) if index < len(raw_palette)
                           else generated_colour(index))

        selection = doc.Selection
        lines: list[str] = []
        failures: list[str] = []
        mapping: list[dict[str, Any]] = []
        already = 0
        at_default = 0
        try:
            for (key, members), rgb in zip(groups.items(), colours):
                first = members[0]
                selection.Clear()
                selection.Add(first)
                before = read_rgb(selection)
                # An INSTANCE is compared with the instance default (255, 255, 255),
                # not with the body's (210, 210, 255). 0.3.79 used the body value
                # here, so every instance of an uncoloured assembly counted as
                # "already carried a colour" - a 25-instance / 11-part assembly was
                # told 11 of them had one (reported 2026-11-08, P1-1).
                was_default = is_default(before, instance=True)
                if was_default:
                    at_default += 1
                else:
                    already += 1
                for component in members:
                    back = apply_colour(selection, component, rgb)
                    if back != rgb:
                        failures.append(
                            f"{component.Name} -> "
                            f"{hex_of(back) if back is not None else 'unreadable'}")
                label = self._part_label(first) if not per_instance else str(first.Name)
                names = ", ".join(str(member.Name) for member in members)
                lines.append("  " + hex_of(rgb) + "  " + label
                             + (f"  ({len(members)} instance(s): {names})"
                                if len(members) > 1 else ""))
                mapping.append({
                    "part_number": label,
                    "colour": hex_of(rgb),
                    "rgb": [rgb[0], rgb[1], rgb[2]],
                    "instances": [str(member.Name) for member in members],
                    # null when there was nothing to overwrite: a caller reading
                    # this must not see the CATIA default dressed up as an existing
                    # colour (the 2026-11-08 report, P1-1).
                    "previous_colour": None if was_default else hex_of(before),
                    "previous_was_default": was_default,
                })
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001
                pass

        shown = "\n".join(lines[:MAX_LINES])
        tail = (f"\n  ... {len(lines) - MAX_LINES} more"
                if len(lines) > MAX_LINES else "")
        instance_total = sum(len(members) for members in groups.values())
        generated = max(0, len(groups) - len(raw_palette))
        head = (f"{len(groups)} colour(s) over {instance_total} instance(s) in "
                f"'{doc_name}'"
                + (" - one per INSTANCE" if per_instance else " - one per part")
                + f" (palette of {len(raw_palette)}"
                + (f", {generated} generated" if generated else "")
                + "):")
        notes = []
        # The count is taken once per GROUP, and a group is one instance when
        # per_instance=true and one part otherwise - so the label has to follow
        # the mode. 0.3.80 wrote "part(s)" unconditionally, which said
        # "25 part(s) were at the assembly default" about 11 parts / 25
        # instances in the same sentence that had just declared "one per
        # INSTANCE" (reported 2026-11-08, P3-3).
        unit = "instance(s)" if per_instance else "part(s)"
        if at_default:
            notes.append(f"{at_default} {unit} were at the assembly default "
                         f"({hex_of(UNCOLOURED)} or {hex_of(UNCOLOURED_INSTANCE)} "
                         "- no colour of their own)")
        if already:
            notes.append(f"{already} {unit} already carried a colour, which was "
                         "overwritten")
        if failures:
            notes.append("did NOT take: " + "; ".join(failures[:8])
                         + (f" and {len(failures) - 8} more"
                            if len(failures) > 8 else ""))
        else:
            notes.append("every colour read back exactly")
        message = (head + "\n" + shown + tail + "\n" + "; ".join(notes) + "."
                   + " Instance colours live in the CATProduct (the .CATPart files "
                   "are untouched) and survive save + reopen. Not saved yet: call "
                   "catia_save_document.")
        if not structured:
            return message
        return operation_result(
            tool="catia_colorize_assembly",
            ok=not failures,
            code="COLOURIZED" if not failures else "COLOUR_PARTIAL",
            message=message,
            data={
                "parts": len(groups),
                "instances": instance_total,
                "per_instance": per_instance,
                "palette_size": len(raw_palette),
                "generated": generated,
                "were_at_default": at_default,
                "were_coloured": already,
                "failed": failures,
                "default_colour": hex_of(UNCOLOURED_INSTANCE),
                # Both values count as "no colour of their own" - see
                # catia_mcp.colours.is_default. A caller that wants to test its
                # own read-back should compare against this list, not against
                # default_colour alone.
                "default_appearances": [hex_of(UNCOLOURED),
                                        hex_of(UNCOLOURED_INSTANCE)],
                "mapping": mapping,
            },
            modified=True,
            next_actions=[
                "Save the assembly: catia_save_document (the colours are in the "
                "CATProduct)",
                "Read them back with catia_get_color or "
                "catia_list_components(include_color=true)",
            ] if not failures else [
                "The instances listed in data.failed did not take the colour - "
                "re-run with part_numbers=[...] for those parts, or set them one by "
                "one with catia_set_color to see the per-call detail",
            ],
        )

    # ── catia_get_color ───────────────────────────────────────────────────
    def _get_color(self, args: dict[str, Any]) -> dict[str, Any]:
        target = args.get("target")
        # Same ordering as _set_color: a face has no colour of its own on this
        # build, which is answerable without opening a session.
        if isinstance(target, str):
            face = self._face_index(target)
            if face is not None:
                self._refuse_face_colour(face)
        self.conn.ensure_connected()
        kind, tree = self._tree()
        doc = self.conn.active_document
        doc_name = str(getattr(doc, "Name", "?"))
        selection = doc.Selection

        if kind == "product":
            if target is not None:
                component = AssemblyTools._resolve_component(tree, target)
                back = self._read_one(selection, component)
                msg = (f"'{component.Name}' in '{doc_name}': {self._describe(back)}"
                       + uncoloured_note(back, instance=True))
                return success_result(
                    "catia_get_color", msg,
                    data={"document": doc_name, "kind": "product",
                          "target": str(component.Name),
                          "rgb": list(back) if back is not None else None},
                    modified=False,
                )
            lines = []
            items: list[dict[str, Any]] = []
            count = int(tree.Products.Count)
            for index in range(1, count + 1):
                component = tree.Products.Item(index)
                back = self._read_one(selection, component)
                lines.append(f"  {component.Name}: {self._describe(back)}"
                             + uncoloured_note(back, instance=True))
                items.append({"name": str(component.Name),
                              "rgb": list(back) if back is not None else None})
            if not lines:
                return success_result(
                    "catia_get_color", f"'{doc_name}' holds no component.",
                    data={"document": doc_name, "kind": "product", "items": []},
                    modified=False,
                )
            shown = "\n".join(lines[:MAX_LINES])
            tail = (f"\n  ... {len(lines) - MAX_LINES} more"
                    if len(lines) > MAX_LINES else "")
            return success_result(
                "catia_get_color",
                f"{len(lines)} component(s) in '{doc_name}':\n" + shown + tail,
                data={"document": doc_name, "kind": "product",
                      "count": len(lines), "items": items},
                modified=False,
            )

        if target is not None:
            name = str(target)
            # The read-back has to accept what the writer accepts, or a face
            # colour can be set and never checked (2026-11-15 report C5 asked for
            # the colour; a reply that cannot read it back would be the same
            # defect one step later).
            node, where, parent_set = PartDesignTools._find_tree_node(tree, name)
            if node is None:
                raise ArgumentRejected(
                    f"No tree node named '{name}' in '{doc_name}'. Use "
                    "catia_list_bodies, catia_list_features or "
                    "catia_gsd_list_elements to see the names."
                )
            back = self._read_one(selection, node)
            where_text = where + (f" in '{parent_set}'" if parent_set else "")
            msg = (f"'{name}' ({where_text}) in '{doc_name}': {self._describe(back)}"
                   + uncoloured_note(back))
            return success_result(
                "catia_get_color", msg,
                data={"document": doc_name, "kind": "part", "target": name,
                      "location": where_text,
                      "rgb": list(back) if back is not None else None},
                modified=False,
            )

        lines = []
        items = []
        for index in range(1, int(tree.Bodies.Count) + 1):
            body = tree.Bodies.Item(index)
            back = self._read_one(selection, body)
            lines.append(f"  '{body.Name}': {self._describe(back)}"
                         + uncoloured_note(back))
            items.append({"name": str(body.Name),
                          "rgb": list(back) if back is not None else None})
        if not lines:
            return success_result(
                "catia_get_color", f"'{doc_name}' holds no body.",
                data={"document": doc_name, "kind": "part", "items": []},
                modified=False,
            )
        return success_result(
            "catia_get_color",
            f"{len(lines)} body(ies) in '{doc_name}':\n" + "\n".join(lines),
            data={"document": doc_name, "kind": "part",
                  "count": len(lines), "items": items},
            modified=False,
        )

    @staticmethod
    def _read_one(selection: Any, node: Any) -> tuple[int, int, int] | None:
        selection.Clear()
        selection.Add(node)
        value = read_rgb(selection)
        selection.Clear()
        return value

    @staticmethod
    def _describe(rgb: tuple[int, int, int] | None) -> str:
        if rgb is None:
            return "unreadable (VisProperties gave no colour)"
        return f"{hex_of(rgb)} = {rgb}"
