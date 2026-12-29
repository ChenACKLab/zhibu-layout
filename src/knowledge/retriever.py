"""Module 2: 3-tier traceable knowledge funnel (L1 rules -> L2 datasheet/OSHW -> L3 explicit fallback)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import yaml
from pypdf import PdfReader

from src.schemas.board_context import BoardContext, ComponentInfo
from src.schemas.layout_constraints import (
    ConstraintCitation,
    ConstraintTargets,
    ConstraintsSummary,
    FallbackNotice,
    LayoutConstraint,
    LayoutConstraints,
    SourceLevelCounts,
)

from src.paths import get_datasheet_dir, get_oshw_index_path, get_rules_path, get_zhibu_home

REPO_ROOT = get_zhibu_home()
DEFAULT_RULES_PATH = get_rules_path()
DEFAULT_DATASHEET_DIR = get_datasheet_dir()
DEFAULT_OSHW_INDEX = get_oshw_index_path()

PDF_LAYOUT_KEYWORDS = (
    "layout guideline",
    "pcb layout",
    "layout consideration",
    "decoupling",
    "bypass capacitor",
    "crystal",
    "ground plane",
    "thermal pad",
    "布局",
    "去耦",
)


class OnlineKnowledgePlugin(Protocol):
    """Extension slot for future online datasheet / OSHWHub retrieval plugins."""

    def fetch_constraints(self, component: ComponentInfo, context: BoardContext) -> list[dict[str, Any]]:
        ...


def _parse_markdown_datasheet(md_path: Path) -> dict[str, Any] | None:
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    meta = yaml.safe_load(parts[1]) or {}
    body = parts[2]

    sections: list[dict[str, Any]] = []
    current_heading: str | None = None
    current_lines: list[str] = []

    for line in body.splitlines():
        if line.startswith("## "):
            if current_heading:
                sections.append(_parse_md_section(current_heading, current_lines))
            current_heading = line[3:].strip()
            current_lines = []
        else:
            current_lines.append(line)
    if current_heading:
        sections.append(_parse_md_section(current_heading, current_lines))

    return {
        "file": md_path.name,
        "lcsc_parts": [str(x).upper() for x in (meta.get("lcsc_parts") or [])],
        "mpn_patterns": [str(x).upper() for x in (meta.get("mpn_patterns") or [])],
        "source_id": str(meta.get("source_id") or md_path.stem),
        "document_title": str(meta.get("document_title") or md_path.stem),
        "sections": [s for s in sections if s],
    }


def _parse_md_section(heading: str, lines: list[str]) -> dict[str, Any]:
    data: dict[str, Any] = {
        "location": heading,
        "category": "GENERAL",
        "priority": "P1",
        "params": {},
        "target_nets": [],
        "excerpt": "",
    }
    for raw_line in lines:
        line = raw_line.strip()
        if not line.startswith("- "):
            continue
        kv = line[2:].split(":", 1)
        if len(kv) != 2:
            continue
        key, val_raw = kv[0].strip(), kv[1].strip()
        try:
            val = yaml.safe_load(val_raw)
        except Exception:
            val = val_raw.strip('"').strip("'")
        if key == "category":
            data["category"] = str(val)
        elif key == "priority":
            data["priority"] = str(val)
        elif key == "target_nets" and isinstance(val, list):
            data["target_nets"] = [str(x) for x in val]
        elif key == "excerpt":
            data["excerpt"] = str(val)
        else:
            data["params"][key] = val
    return data


def _extract_pdf_datasheet_snippets(pdf_path: Path, max_hits: int = 3) -> list[dict[str, Any]]:
    """Extract real layout guideline snippets with exact 1-based page numbers from a local PDF."""
    hits: list[dict[str, Any]] = []
    try:
        reader = PdfReader(str(pdf_path))
    except Exception:
        return hits

    for page_idx, page in enumerate(reader.pages, start=1):
        try:
            txt = page.extract_text() or ""
        except Exception:
            continue
        lower = txt.lower()
        matched_kws = [kw for kw in PDF_LAYOUT_KEYWORDS if kw in lower]
        if not matched_kws:
            continue
        # Extract concise window around first matched keyword
        first_kw = matched_kws[0]
        pos = lower.find(first_kw)
        start = max(0, pos - 80)
        end = min(len(txt), pos + 260)
        snippet = re.sub(r"\s+", " ", txt[start:end]).strip()
        category = "GENERAL"
        if any(k in lower for k in ("decoupling", "bypass", "去耦")):
            category = "DECOUPLING"
        elif any(k in lower for k in ("crystal", "oscillator")):
            category = "CRYSTAL_CLOCK"
        elif any(k in lower for k in ("thermal", "power loop")):
            category = "THERMAL_POWER_LOOP"
        hits.append(
            {
                "location": f"p.{page_idx} (matched: {', '.join(matched_kws[:3])})",
                "category": category,
                "priority": "P0" if category in {"DECOUPLING", "CRYSTAL_CLOCK"} else "P1",
                "params": {"pdf_page": page_idx},
                "target_nets": [],
                "excerpt": snippet,
            }
        )
        if len(hits) >= max_hits:
            break
    return hits


def _matches_component(comp: ComponentInfo, lcsc_list: list[str], mpn_patterns: list[str]) -> bool:
    if comp.lcsc_part and comp.lcsc_part.upper() in lcsc_list:
        return True
    haystack = f"{comp.name} {comp.mpn or ''} {comp.value or ''}".upper()
    return any(pat in haystack for pat in mpn_patterns if pat)


def _is_key_ic_requiring_datasheet(comp: ComponentInfo) -> bool:
    # Standard passive crystals (Y*) are fully governed by deterministic L1 rule R-XTAL-001
    # (<= 6 mm proximity + TOP no-pour + ref-layer no-wires + GND via fence); never spam L3 warnings for them.
    if comp.category_hint in {"MCU", "POWER_IC"}:
        return True
    if comp.designator.upper().startswith("U") and len(comp.pins) >= 4:
        return True
    return False


class KnowledgeRetriever:
    """Builds traceable `LayoutConstraints` from L1 rules, L2 local datasheets/OSHW, and L3 fallbacks."""

    def __init__(
        self,
        *,
        rules_path: Path | None = None,
        datasheet_dir: Path | None = None,
        oshw_index_path: Path | None = None,
        online_plugins: list[OnlineKnowledgePlugin] | None = None,
    ) -> None:
        self.rules_path = rules_path if rules_path is not None else get_rules_path()
        self.datasheet_dir = datasheet_dir if datasheet_dir is not None else get_datasheet_dir()
        self.oshw_index_path = oshw_index_path if oshw_index_path is not None else get_oshw_index_path()
        self.online_plugins = online_plugins or []

    def _load_l1_rules(self) -> list[dict[str, Any]]:
        if not self.rules_path.exists():
            return []
        data = yaml.safe_load(self.rules_path.read_text(encoding="utf-8")) or {}
        return list(data.get("rules") or [])

    def _load_md_datasheets(self) -> list[dict[str, Any]]:
        docs: list[dict[str, Any]] = []
        if not self.datasheet_dir.exists():
            return docs
        for md in sorted(self.datasheet_dir.glob("*.md")):
            parsed = _parse_markdown_datasheet(md)
            if parsed:
                docs.append(parsed)
        return docs

    def _load_oshw_cases(self) -> list[dict[str, Any]]:
        if not self.oshw_index_path.exists():
            return []
        data = yaml.safe_load(self.oshw_index_path.read_text(encoding="utf-8")) or {}
        return list(data.get("cases") or [])

    def retrieve(self, context: BoardContext) -> LayoutConstraints:
        constraints: list[LayoutConstraint] = []
        fallback_notices: list[FallbackNotice] = []
        seq = 1

        def next_id() -> str:
            nonlocal seq
            cid = f"C-{seq:03d}"
            seq += 1
            return cid

        net_type_map = {n.name: n.net_type for n in context.nets}

        # Map each power net to IC components connected to it (for decoupling pairing hints)
        power_net_to_ics: dict[str, list[str]] = {}
        for comp in context.components:
            if comp.category_hint in {"MCU", "POWER_IC"} or (comp.designator.upper().startswith("U") and len(comp.pins) >= 4):
                for p in comp.pins:
                    if p.net and net_type_map.get(p.net) == "POWER":
                        power_net_to_ics.setdefault(p.net, [])
                        if comp.designator not in power_net_to_ics[p.net]:
                            power_net_to_ics[p.net].append(comp.designator)

        # ---------------- L1: Common hardware rules ----------------
        board_area = max(context.board.bbox_mm.width * context.board.bbox_mm.height, 1.0)
        comp_area = sum(c.body_size_mm.width * c.body_size_mm.height for c in context.components)
        density_ratio = round(comp_area / board_area, 3)

        for rule in self._load_l1_rules():
            rule_id = str(rule["rule_id"])
            cat = str(rule["category"])
            prio = str(rule["priority"])
            params = dict(rule.get("params") or {})
            citation = ConstraintCitation(
                source_id=f"rules/common_rules.yaml#{rule_id}",
                location=rule_id,
                excerpt=str(rule.get("excerpt") or rule.get("description", "")),
            )

            applies_cats = set(rule.get("applies_to_categories") or [])
            feature = rule.get("applies_to_board_feature")

            if applies_cats:
                matched_comps = [c for c in context.components if c.category_hint in applies_cats]
                if not matched_comps:
                    continue
                if cat == "DECOUPLING":
                    # Emit concrete target info including associated power nets and ICs
                    cap_des = [c.designator for c in matched_comps]
                    pwr_nets = sorted(
                        {p.net for c in matched_comps for p in c.pins if p.net and net_type_map.get(p.net) == "POWER"}
                    )
                    linked_ics = sorted({ic for pn in pwr_nets for ic in power_net_to_ics.get(pn, [])})
                    params["linked_ics"] = linked_ics
                    constraints.append(
                        LayoutConstraint(
                            constraint_id=next_id(),
                            category="DECOUPLING",
                            priority=prio,  # type: ignore[arg-type]
                            title=str(rule["title"]),
                            description=f"{rule['description']} 涉及电容：{', '.join(cap_des)}；关联芯片：{', '.join(linked_ics) or '见网表'}。",
                            targets=ConstraintTargets(designators=cap_des + linked_ics, nets=pwr_nets),
                            params=params,
                            source_level="L1_LOCAL",
                            citation=citation,
                        )
                    )
                else:
                    des_list = [c.designator for c in matched_comps]
                    # Also include edge-candidate keys/buttons under EDGE_CONNECTOR
                    if cat == "EDGE_CONNECTOR":
                        for extra in context.components:
                            if extra.is_edge_candidate and extra.designator not in des_list:
                                des_list.append(extra.designator)
                    constraints.append(
                        LayoutConstraint(
                            constraint_id=next_id(),
                            category=cat,  # type: ignore[arg-type]
                            priority=prio,  # type: ignore[arg-type]
                            title=str(rule["title"]),
                            description=f"{rule['description']} 目标器件：{', '.join(des_list)}。",
                            targets=ConstraintTargets(designators=des_list),
                            params=params,
                            source_level="L1_LOCAL",
                            citation=citation,
                        )
                    )
            elif feature == "mounting_holes" and context.board.mounting_holes:
                hole_ids = [h.id for h in context.board.mounting_holes]
                params["hole_count"] = len(hole_ids)
                constraints.append(
                    LayoutConstraint(
                        constraint_id=next_id(),
                        category="MOUNTING_KEEPOUT",
                        priority=prio,  # type: ignore[arg-type]
                        title=str(rule["title"]),
                        description=f"{rule['description']} 板上共 {len(hole_ids)} 处安装孔。",
                        targets=ConstraintTargets(),
                        params=params,
                        source_level="L1_LOCAL",
                        citation=citation,
                    )
                )
            elif feature == "diff_pairs" and (
                context.design_rules.diff_pairs or any(n.net_type == "DIFF" for n in context.nets)
            ):
                diff_nets = sorted(
                    {n.name for n in context.nets if n.net_type == "DIFF"}
                    | {x for dp in context.design_rules.diff_pairs for x in (dp.pos_net, dp.neg_net)}
                )
                constraints.append(
                    LayoutConstraint(
                        constraint_id=next_id(),
                        category="DIFF_PAIR",
                        priority=prio,  # type: ignore[arg-type]
                        title=str(rule["title"]),
                        description=f"{rule['description']} 差分网络：{', '.join(diff_nets)}。",
                        targets=ConstraintTargets(nets=diff_nets),
                        params=params,
                        source_level="L1_LOCAL",
                        citation=citation,
                    )
                )
            elif feature == "always":
                if cat == "ASSEMBLY_SIDE_POLICY":
                    has_bottom_already = any(c.layer == "BOTTOM" for c in context.components)
                    threshold = float(params.get("high_density_area_ratio_threshold", 0.42))
                    if context.stackup.copper_layer_count >= 4 or density_ratio >= threshold or has_bottom_already:
                        rec_mode = str(params.get("multilayer_default_mode", "DOUBLE_SIDE_ALLOWED"))
                    else:
                        rec_mode = str(params.get("two_layer_default_mode", "SINGLE_SIDE_PREFERRED"))
                    params["recommended_placement_mode"] = rec_mode
                    params["board_area_density_ratio"] = density_ratio
                    params["copper_layer_count"] = context.stackup.copper_layer_count
                elif cat == "STACKUP_REFERENCE":
                    layers_for_pour = (
                        params.get("four_layer_pour_layers", ["TOP", "INNER_1", "INNER_2", "BOTTOM"])
                        if context.stackup.copper_layer_count >= 4
                        else params.get("two_layer_pour_layers", ["TOP", "BOTTOM"])
                    )
                    params["recommended_ground_pour_layers"] = layers_for_pour
                    params["copper_layer_count"] = context.stackup.copper_layer_count

                constraints.append(
                    LayoutConstraint(
                        constraint_id=next_id(),
                        category=cat,  # type: ignore[arg-type]
                        priority=prio,  # type: ignore[arg-type]
                        title=str(rule["title"]),
                        description=str(rule["description"]),
                        targets=ConstraintTargets(),
                        params=params,
                        source_level="L1_LOCAL",
                        citation=citation,
                    )
                )

        # ---------------- L2: Local Datasheets (Markdown + PDF) & Online Plugins ----------------
        md_docs = self._load_md_datasheets()
        pdf_files = sorted(self.datasheet_dir.glob("*.pdf")) if self.datasheet_dir.exists() else []
        datasheet_hit_designators: set[str] = set()

        for comp in context.components:
            # 2a. Markdown datasheet snippets
            for doc in md_docs:
                if not _matches_component(comp, doc["lcsc_parts"], doc["mpn_patterns"]):
                    continue
                datasheet_hit_designators.add(comp.designator)
                comp_nets = {p.net for p in comp.pins if p.net}
                for sec in doc["sections"]:
                    sec_nets = [n for n in sec.get("target_nets", []) if n in comp_nets]
                    constraints.append(
                        LayoutConstraint(
                            constraint_id=next_id(),
                            category=sec["category"],  # type: ignore[arg-type]
                            priority=sec["priority"],  # type: ignore[arg-type]
                            title=f"[{comp.designator} / {comp.name}] {sec['location']}",
                            description=sec["excerpt"] or f"遵循 {doc['document_title']} {sec['location']} 布局要求。",
                            targets=ConstraintTargets(designators=[comp.designator], nets=sec_nets),
                            params=dict(sec.get("params") or {}),
                            source_level="L2_DATASHEET",
                            citation=ConstraintCitation(
                                source_id=f"knowledge_base/datasheets/{doc['file']} ({doc['source_id']})",
                                location=str(sec["location"]),
                                excerpt=str(sec["excerpt"]),
                            ),
                            needs_human_review=False,
                        )
                    )

            # 2b. Local PDF datasheets (match filename by LCSC ID or MPN token)
            match_tokens = [
                tok.upper()
                for tok in (comp.lcsc_part, comp.mpn, comp.name)
                if tok and len(tok.strip()) >= 4
            ]
            for pdf_path in pdf_files:
                stem_up = pdf_path.stem.upper()
                if not any(tok in stem_up for tok in match_tokens):
                    continue
                snippets = _extract_pdf_datasheet_snippets(pdf_path)
                if snippets:
                    datasheet_hit_designators.add(comp.designator)
                    for sn in snippets:
                        constraints.append(
                            LayoutConstraint(
                                constraint_id=next_id(),
                                category=sn["category"],  # type: ignore[arg-type]
                                priority=sn["priority"],  # type: ignore[arg-type]
                                title=f"[{comp.designator} / {comp.name}] PDF 手册条款 ({sn['location']})",
                                description=f"从本地原厂 PDF 提取布局条款：{sn['excerpt']}",
                                targets=ConstraintTargets(designators=[comp.designator]),
                                params=dict(sn["params"]),
                                source_level="L2_DATASHEET",
                                citation=ConstraintCitation(
                                    source_id=f"knowledge_base/datasheets/{pdf_path.name}",
                                    location=str(sn["location"]),
                                    excerpt=str(sn["excerpt"]),
                                ),
                                needs_human_review=False,
                            )
                        )

            # 2c. Optional online plugin slot
            for plugin in self.online_plugins:
                try:
                    plugin_items = plugin.fetch_constraints(comp, context) or []
                except Exception:
                    plugin_items = []
                for item in plugin_items:
                    datasheet_hit_designators.add(comp.designator)
                    constraints.append(
                        LayoutConstraint(
                            constraint_id=next_id(),
                            category=item.get("category", "GENERAL"),
                            priority=item.get("priority", "P1"),
                            title=str(item["title"]),
                            description=str(item["description"]),
                            targets=ConstraintTargets(
                                designators=list(item.get("designators") or [comp.designator]),
                                nets=list(item.get("nets") or []),
                            ),
                            params=dict(item.get("params") or {}),
                            source_level=item.get("source_level", "L2_DATASHEET"),
                            citation=ConstraintCitation(
                                source_id=str(item["source_id"]),
                                location=str(item["location"]),
                                excerpt=str(item.get("excerpt", "")),
                            ),
                            needs_human_review=bool(item.get("needs_human_review", False)),
                        )
                    )

        # ---------------- L2: OSHW reference cases ----------------
        for case in self._load_oshw_cases():
            match_mpns = [str(m).upper() for m in (case.get("match_mpns") or [])]
            matched_des = [
                c.designator
                for c in context.components
                if _matches_component(c, [], match_mpns)
            ]
            if not matched_des:
                continue
            constraints.append(
                LayoutConstraint(
                    constraint_id=next_id(),
                    category=str(case.get("category", "GENERAL")),  # type: ignore[arg-type]
                    priority=str(case.get("priority", "P1")),  # type: ignore[arg-type]
                    title=str(case["title"]),
                    description=str(case["description"]),
                    targets=ConstraintTargets(designators=matched_des),
                    params=dict(case.get("params") or {}),
                    source_level="L2_OSHW",
                    citation=ConstraintCitation(
                        source_id=f"knowledge_base/oshw_cases/index.yaml#{case['case_id']}",
                        location=str(case.get("source_url") or case["case_id"]),
                        excerpt=str(case["description"]),
                    ),
                    needs_human_review=False,
                )
            )

        # ---------------- L3: Explicit traceable fallback for unindexed key ICs ----------------
        for comp in context.components:
            if not _is_key_ic_requiring_datasheet(comp):
                continue
            if comp.designator in datasheet_hit_designators:
                continue
            reason = (
                f"本地知识库未收录器件 {comp.designator}（型号: {comp.name}, 立创编号: {comp.lcsc_part or 'N/A'}）"
                f"的原厂 Datasheet Layout Guidelines 片段，已按 L3 通用工程原则降级处理，严禁编造手册条款。"
            )
            constraints.append(
                LayoutConstraint(
                    constraint_id=next_id(),
                    category="GENERAL",
                    priority="P1",
                    title=f"[{comp.designator} / {comp.name}] L3 降级提示（待人工核对手册）",
                    description="暂按通用去耦就近、信号短直与周围保留 ≥ 0.8 mm 走线通道原则布局，请在投板前对照原厂 Datasheet 复核特殊引脚/散热要求。",
                    targets=ConstraintTargets(designators=[comp.designator]),
                    params={"fallback_keepout_margin_mm": 0.8},
                    source_level="L3_FALLBACK",
                    citation=ConstraintCitation(
                        source_id="zhibu-layout/L3_FALLBACK_POLICY",
                        location="NO_L2_DATASHEET_HIT",
                        excerpt="未命中 L2 芯片手册，显式降级为通用硬件布局策略并标记人工复核。",
                    ),
                    fallback_reason=reason,
                    needs_human_review=True,
                )
            )
            fallback_notices.append(
                FallbackNotice(
                    designator=comp.designator,
                    lcsc_part=comp.lcsc_part,
                    mpn=comp.mpn or comp.name,
                    reason=reason,
                    suggested_action=(
                        f"可将 {comp.lcsc_part or comp.name} 的原厂 PDF 或 Markdown 布局摘录放入 "
                        "knowledge_base/datasheets/ 目录后重新运行，即可升级为 L2_DATASHEET 可溯源约束。"
                    ),
                )
            )

        counts = SourceLevelCounts(
            L1_LOCAL=sum(1 for c in constraints if c.source_level == "L1_LOCAL"),
            L2_DATASHEET=sum(1 for c in constraints if c.source_level == "L2_DATASHEET"),
            L2_OSHW=sum(1 for c in constraints if c.source_level == "L2_OSHW"),
            L3_FALLBACK=sum(1 for c in constraints if c.source_level == "L3_FALLBACK"),
        )
        summary = ConstraintsSummary(
            total_constraints=len(constraints),
            by_source_level=counts,
            needs_human_review_count=sum(1 for c in constraints if c.needs_human_review),
        )

        return LayoutConstraints(
            schema_version="1.0",
            project_name=context.project.name,
            generated_at=datetime.now(timezone.utc),
            summary=summary,
            constraints=constraints,
            fallback_notices=fallback_notices,
        )
