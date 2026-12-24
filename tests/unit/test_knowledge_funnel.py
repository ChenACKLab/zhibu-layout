"""Unit tests for Module 2 (3-tier traceable knowledge funnel, ACC-03)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from pypdf import PdfWriter

from src.knowledge import KnowledgeRetriever
from src.schemas.board_context import (
    BBoxMm,
    BoardContext,
    BoardGeometry,
    CanvasOriginMil,
    ComponentInfo,
    DesignRules,
    DiffPairSpec,
    EdaMeta,
    MountingHole,
    NetInfo,
    PinInfo,
    PoseMm,
    ProjectMeta,
    SizeMm,
    StackupInfo,
)


def _make_sample_context(*, include_unknown_ic: bool = True, copper_layers: int = 2) -> BoardContext:
    now = datetime.now(timezone.utc)
    comps = [
        ComponentInfo(
            primitive_id="u1",
            designator="U1",
            name="AMS1117-3.3",
            lcsc_part="C6186",
            footprint="SOT-223",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=10, y_mm=10, rotation_deg=0),
            body_size_mm=SizeMm(width=7.0, height=6.5),
            pins=[
                PinInfo(pad_number="1", net="GND", rel_x_mm=-2, rel_y_mm=0, abs_x_mm=8, abs_y_mm=10),
                PinInfo(pad_number="2", net="3V3", rel_x_mm=0, rel_y_mm=0, abs_x_mm=10, abs_y_mm=10),
                PinInfo(pad_number="3", net="VBUS", rel_x_mm=2, rel_y_mm=0, abs_x_mm=12, abs_y_mm=10),
            ],
            category_hint="POWER_IC",
        ),
        ComponentInfo(
            primitive_id="u2",
            designator="U2",
            name="CH340C",
            lcsc_part="C84681",
            footprint="SOP-16",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=25, y_mm=15, rotation_deg=0),
            body_size_mm=SizeMm(width=9.8, height=7.8),
            pins=[
                PinInfo(pad_number="1", net="GND", rel_x_mm=-3, rel_y_mm=-2, abs_x_mm=22, abs_y_mm=13),
                PinInfo(pad_number="5", net="USB_DP", rel_x_mm=-3, rel_y_mm=0, abs_x_mm=22, abs_y_mm=15),
                PinInfo(pad_number="6", net="USB_DM", rel_x_mm=-3, rel_y_mm=1, abs_x_mm=22, abs_y_mm=16),
                PinInfo(pad_number="16", net="3V3", rel_x_mm=3, rel_y_mm=2, abs_x_mm=28, abs_y_mm=17),
            ],
            category_hint="MCU",
        ),
        ComponentInfo(
            primitive_id="c3",
            designator="C3",
            name="100nF",
            lcsc_part="C14663",
            footprint="C0603",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=35, y_mm=10, rotation_deg=0),
            body_size_mm=SizeMm(width=2.0, height=1.2),
            pins=[
                PinInfo(pad_number="1", net="3V3", rel_x_mm=-0.8, rel_y_mm=0, abs_x_mm=34.2, abs_y_mm=10),
                PinInfo(pad_number="2", net="GND", rel_x_mm=0.8, rel_y_mm=0, abs_x_mm=35.8, abs_y_mm=10),
            ],
            category_hint="DECOUPLING_CAP",
        ),
        ComponentInfo(
            primitive_id="j1",
            designator="J1",
            name="TYPE-C 16PIN",
            lcsc_part="C2765186",
            footprint="USB-C",
            mount_type="MIXED",
            layer="TOP",
            current_pose=PoseMm(x_mm=5, y_mm=15, rotation_deg=0),
            body_size_mm=SizeMm(width=9.5, height=7.5),
            pins=[],
            category_hint="INTERFACE_CONN",
            is_edge_candidate=True,
        ),
    ]
    if include_unknown_ic:
        comps.append(
            ComponentInfo(
                primitive_id="u99",
                designator="U99",
                name="EXOTIC_SENSOR_XYZ9000",
                lcsc_part="C9999999",
                footprint="QFN-16",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=30, y_mm=25, rotation_deg=0),
                body_size_mm=SizeMm(width=4.0, height=4.0),
                pins=[
                    PinInfo(pad_number=str(i), net="3V3" if i == 1 else "GND", rel_x_mm=0, rel_y_mm=0, abs_x_mm=30, abs_y_mm=25)
                    for i in range(1, 7)
                ],
                category_hint="OTHER",
            )
        )

    return BoardContext(
        project=ProjectMeta(
            name="funnel_test",
            project_path="E:/test/funnel.eprj3",
            project_uuid="p1",
            board_name="Board1",
            pcb_uuid="pcb1",
            parsed_at=now,
        ),
        eda_meta=EdaMeta(cli_version="4.1.128", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (46, 0), (46, 34), (0, 34)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=46, max_y=34, width=46, height=34),
            mounting_holes=[MountingHole(id="H1", x_mm=3.5, y_mm=3.5, drill_diameter_mm=3.2, keepout_radius_mm=2.9)],
        ),
        stackup=StackupInfo(copper_layer_count=copper_layers, layers=[]),
        design_rules=DesignRules(
            rule_config_name="Default",
            min_clearance_mm=0.15,
            min_trace_width_mm=0.15,
            min_via_drill_mm=0.3,
            min_via_diameter_mm=0.6,
            diff_pairs=[DiffPairSpec(name="USB_DIFF", pos_net="USB_DP", neg_net="USB_DM")],
        ),
        components=comps,
        nets=[
            NetInfo(name="3V3", net_type="POWER", pin_refs=["U1.2", "U2.16", "C3.1"]),
            NetInfo(name="VBUS", net_type="POWER", pin_refs=["U1.3"]),
            NetInfo(name="GND", net_type="GROUND", pin_refs=["U1.1", "U2.1", "C3.2"]),
            NetInfo(name="USB_DP", net_type="DIFF", pin_refs=["U2.5"]),
            NetInfo(name="USB_DM", net_type="DIFF", pin_refs=["U2.6"]),
        ],
    )


def test_knowledge_funnel_hits_l1_l2_and_explicit_l3_fallback() -> None:
    ctx = _make_sample_context(include_unknown_ic=True, copper_layers=2)
    out = KnowledgeRetriever().retrieve(ctx)

    # All three tiers must be populated with valid traceable citations
    assert out.summary.by_source_level.L1_LOCAL >= 5
    assert out.summary.by_source_level.L2_DATASHEET >= 3  # AMS1117 + CH340C (2 sections)
    assert out.summary.by_source_level.L2_OSHW >= 1       # CH340C OSHW case
    assert out.summary.by_source_level.L3_FALLBACK == 1   # U99 unindexed exotic IC

    # Every constraint must carry non-empty citation
    for c in out.constraints:
        assert c.citation.source_id
        assert c.citation.location

    # U99 must trigger explicit L3_FALLBACK + fallback_notices with human review
    l3_items = [c for c in out.constraints if c.source_level == "L3_FALLBACK"]
    assert l3_items[0].targets.designators == ["U99"]
    assert l3_items[0].needs_human_review is True
    assert l3_items[0].fallback_reason and "U99" in l3_items[0].fallback_reason
    assert len(out.fallback_notices) == 1
    assert out.fallback_notices[0].designator == "U99"


def test_knowledge_funnel_adapts_side_policy_for_multilayer_board() -> None:
    ctx_4l = _make_sample_context(include_unknown_ic=False, copper_layers=4)
    out = KnowledgeRetriever().retrieve(ctx_4l)

    side_rules = [c for c in out.constraints if c.category == "ASSEMBLY_SIDE_POLICY"]
    assert len(side_rules) == 1
    assert side_rules[0].params["recommended_placement_mode"] == "DOUBLE_SIDE_ALLOWED"

    stack_rules = [c for c in out.constraints if c.category == "STACKUP_REFERENCE"]
    assert "INNER_1" in stack_rules[0].params["recommended_ground_pour_layers"]


def test_local_pdf_datasheet_page_citation_extraction(tmp_path: Path) -> None:
    # Create a real minimal PDF containing layout text on page 1 to verify pypdf extractor
    pdf_path = tmp_path / "C9999999_EXOTIC_SENSOR.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    # Write a minimal PDF content stream with ASCII text
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_dict})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 720 Td (PCB Layout Guidelines: Place 100nF decoupling capacitor within 2mm of VDD.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    with open(pdf_path, "wb") as f:
        writer.write(f)

    ctx = _make_sample_context(include_unknown_ic=True, copper_layers=2)
    out = KnowledgeRetriever(datasheet_dir=tmp_path).retrieve(ctx)

    pdf_hits = [
        c for c in out.constraints
        if c.source_level == "L2_DATASHEET" and "C9999999_EXOTIC_SENSOR.pdf" in c.citation.source_id
    ]
    assert len(pdf_hits) == 1
    assert "p.1" in pdf_hits[0].citation.location
    assert "decoupling" in pdf_hits[0].citation.excerpt.lower()
    # Because U99 hit PDF L2 datasheet, it should no longer be in L3 fallback!
    assert all(n.designator != "U99" for n in out.fallback_notices)
