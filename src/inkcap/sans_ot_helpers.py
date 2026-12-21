"""Pure OpenType table and outline measurement helpers for Inkcap Sans."""

from __future__ import annotations

from typing import Any

from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables

from inkcap import sans_geometry


def contour_slices(glyph: Any) -> list[list[tuple[int, int]]]:
    """Split a simple glyf glyph's flat coordinates into independent contours."""
    if not hasattr(glyph, "endPtsOfContours") or not glyph.endPtsOfContours:
        return []
    coords = [(int(x), int(y)) for x, y in glyph.coordinates]
    contours: list[list[tuple[int, int]]] = []
    start = 0
    for end in glyph.endPtsOfContours:
        contours.append(coords[start : end + 1])
        start = end + 1
    return contours


def contour_flags(glyph: Any) -> list[list[int]]:
    """Split a simple glyf glyph's flags matching contour_slices."""
    if not hasattr(glyph, "endPtsOfContours") or not glyph.endPtsOfContours:
        return []
    flags = [int(f) for f in glyph.flags]
    groups: list[list[int]] = []
    start = 0
    for end in glyph.endPtsOfContours:
        groups.append(flags[start : end + 1])
        start = end + 1
    return groups


def horizontal_runs(
    contours: list[list[tuple[int, int]]],
    scan_y: float,
) -> list[float]:
    """Compute filled horizontal run widths along scan_y."""
    hits: list[float] = []
    for contour in contours:
        n = len(contour)
        for i in range(n):
            x0, y0 = contour[i]
            x1, y1 = contour[(i + 1) % n]
            if (y0 <= scan_y < y1) or (y1 <= scan_y < y0):
                t = (scan_y - y0) / float(y1 - y0)
                hits.append(x0 + t * (x1 - x0))
    hits.sort()
    return [
        hits[j + 1] - hits[j]
        for j in range(0, len(hits) - 1, 2)
        if hits[j + 1] > hits[j]
    ]


def measure_vertical_stem_width(glyph: Any) -> float | None:
    """Measure median horizontal filled-stroke width via multi-height ray scans."""
    if getattr(glyph, "numberOfContours", 0) <= 0 or glyph.isComposite():
        return None
    contours = contour_slices(glyph)
    if not contours:
        return None
    y_min = float(glyph.yMin)
    y_max = float(glyph.yMax)
    height = y_max - y_min
    if height <= 1.0:
        return None
    ink_width = max(1.0, float(glyph.xMax - glyph.xMin))
    run_widths: list[float] = []
    for frac in (0.35, 0.50, 0.65):
        for width in horizontal_runs(contours, y_min + frac * height):
            if 10.0 <= width <= max(160.0, 0.55 * ink_width):
                run_widths.append(width)
    if not run_widths:
        return None
    run_widths.sort()
    return run_widths[len(run_widths) // 2]


def measure_uc_stem(font: TTFont) -> float:
    """Measure representative uppercase vertical stem thickness."""
    glyf = font["glyf"]
    cmap = font.getBestCmap()
    samples: list[float] = []
    for ch in ("H", "I", "E", "T", "L", "N"):
        cp = ord(ch)
        if cp in cmap and cmap[cp] in glyf:
            g = glyf[cmap[cp]]
            if getattr(g, "numberOfContours", 0) > 0 and not g.isComposite():
                g.recalcBounds(glyf)
                w = measure_vertical_stem_width(g)
                if w is not None:
                    samples.append(w)
    if not samples:
        raise ValueError(
            "Cannot measure uppercase vertical stem: no simple sample glyphs (H,I,E,T,L,N) found"
        )
    samples.sort()
    return samples[len(samples) // 2]


def measure_m_center_vertex_y(font: TTFont) -> float:
    """Find interior center valley vertex Y-coordinate of uppercase M."""
    cmap = font.getBestCmap()
    glyf = font["glyf"]
    if ord("M") not in cmap or cmap[ord("M")] not in glyf:
        raise ValueError("Missing uppercase M glyph for center vertex validation")
    g = glyf[cmap[ord("M")]]
    g.recalcBounds(glyf)
    width = float(g.xMax - g.xMin)
    lo_x = float(g.xMin) + 0.25 * width
    hi_x = float(g.xMax) - 0.25 * width
    interior_ys = [float(y) for x, y in g.coordinates if lo_x <= float(x) <= hi_x]
    if not interior_ys:
        return float(g.yMin)
    return min(interior_ys)


def vertical_runs(
    contours: list[list[tuple[int, int]]],
    scan_x: float,
) -> list[float]:
    """Compute filled vertical run heights along scan_x."""
    hits: list[float] = []
    for contour in contours:
        n = len(contour)
        for i in range(n):
            x0, y0 = contour[i]
            x1, y1 = contour[(i + 1) % n]
            if (x0 <= scan_x < x1) or (x1 <= scan_x < x0):
                t = (scan_x - x0) / float(x1 - x0)
                hits.append(y0 + t * (y1 - y0))
    hits.sort()
    return [
        hits[j + 1] - hits[j]
        for j in range(0, len(hits) - 1, 2)
        if hits[j + 1] > hits[j]
    ]


def measure_bowl_join_relief_pct(font: TTFont) -> float:
    """Measure real bowl-join relief ratio (%) across b, d, p, q simple outlines."""
    cmap = font.getBestCmap()
    glyf = font["glyf"]
    ratios: list[float] = []
    for ch in ("b", "d", "p", "q"):
        cp = ord(ch)
        if cp not in cmap or cmap[cp] not in glyf:
            continue
        g = glyf[cmap[cp]]
        if getattr(g, "numberOfContours", 0) < 2 or g.isComposite():
            continue
        g.recalcBounds(glyf)
        contours = contour_slices(g)
        if len(contours) < 2:
            continue
        areas = [
            sans_geometry.contour_signed_area([(float(x), float(y)) for x, y in c])
            for c in contours
        ]
        outer_idx = max(range(len(areas)), key=lambda i: abs(areas[i]))
        inner = contours[next(i for i in range(len(contours)) if i != outer_idx)]
        inner_x_min = min(p[0] for p in inner)
        inner_x_max = max(p[0] for p in inner)
        inner_y_min = min(p[1] for p in inner)
        inner_y_max = max(p[1] for p in inner)
        inner_w = max(1.0, float(inner_x_max - inner_x_min))
        inner_h = max(1.0, float(inner_y_max - inner_y_min))
        join_frac_x = 0.25 if ch in ("b", "p") else 0.75
        scan_x = inner_x_min + join_frac_x * inner_w
        mid_y = inner_y_min + 0.50 * inner_h
        mid_runs = horizontal_runs(contours, mid_y)
        join_runs = vertical_runs(contours, scan_x)
        if mid_runs and join_runs:
            bowl_wall = max(mid_runs)
            if bowl_wall > 1.0:
                ratios.append((min(join_runs) / bowl_wall) * 100.0)
    if not ratios:
        raise ValueError("Cannot measure bowl-join relief on b, d, p, q glyphs")
    ratios.sort()
    return ratios[len(ratios) // 2]


def add_unicode_mapping(font: TTFont, codepoint: int, glyph_name: str) -> None:
    """Register codepoint -> glyph_name across all Unicode cmap subtables."""
    for table in font["cmap"].tables:
        if table.isUnicode() and (table.format != 4 or codepoint <= 0xFFFF):
            table.cmap[codepoint] = glyph_name


def pair_x_advance_adjust(font: TTFont, first: str, second: str) -> float:
    """Sum XAdvance kerning adjustments for (first, second) across GPOS and kern."""
    adjust = 0.0
    if "GPOS" in font:
        gpos = font["GPOS"].table
        if gpos.FeatureList is not None and gpos.LookupList is not None:
            kern_lookups: set[int] = set()
            for rec in gpos.FeatureList.FeatureRecord:
                if rec.FeatureTag == "kern":
                    kern_lookups.update(rec.Feature.LookupListIndex)
            for idx in sorted(kern_lookups):
                lookup = gpos.LookupList.Lookup[idx]
                for raw_sub in lookup.SubTable:
                    sub = getattr(raw_sub, "ExtSubTable", raw_sub)
                    if (
                        getattr(sub, "LookupType", None) != 2
                        and sub.__class__.__name__ != "PairPos"
                    ):
                        continue
                    coverage = getattr(sub, "Coverage", None)
                    if coverage is None or first not in coverage.glyphs:
                        continue
                    if sub.Format == 1:
                        pos_idx = coverage.glyphs.index(first)
                        for pvr in sub.PairSet[pos_idx].PairValueRecord:
                            if pvr.SecondGlyph == second and pvr.Value1 is not None:
                                adjust += float(getattr(pvr.Value1, "XAdvance", 0) or 0)
                    elif sub.Format == 2:
                        c1 = sub.ClassDef1.classDefs.get(first, 0)
                        c2 = sub.ClassDef2.classDefs.get(second, 0)
                        val1 = sub.Class1Record[c1].Class2Record[c2].Value1
                        if val1 is not None:
                            adjust += float(getattr(val1, "XAdvance", 0) or 0)
    if "kern" in font:
        for table in font["kern"].kernTables:
            adjust += float(table.kernTable.get((first, second), 0))
    return adjust


def _init_ot_layout_table(tag: str) -> Any:
    tbl = newTable(tag)
    table = otTables.GSUB() if tag == "GSUB" else otTables.GPOS()
    table.Version = 0x00010000
    table.ScriptList = otTables.ScriptList()
    table.ScriptList.ScriptRecord = []
    dflt_rec = otTables.ScriptRecord()
    dflt_rec.ScriptTag = "DFLT"
    dflt_rec.Script = otTables.Script()
    dflt_rec.Script.DefaultLangSys = otTables.LangSys()
    dflt_rec.Script.DefaultLangSys.LookupOrder = None
    dflt_rec.Script.DefaultLangSys.ReqFeatureIndex = 0xFFFF
    dflt_rec.Script.DefaultLangSys.FeatureIndex = []
    dflt_rec.Script.LangSysRecord = []
    table.ScriptList.ScriptRecord.append(dflt_rec)
    table.FeatureList = otTables.FeatureList()
    table.FeatureList.FeatureRecord = []
    table.LookupList = otTables.LookupList()
    table.LookupList.Lookup = []
    tbl.table = table
    return tbl


def sort_feature_list(table: Any) -> None:
    """Stably sort FeatureList records by FeatureTag and remap Script/LangSys indices."""
    feat_list = getattr(table, "FeatureList", None)
    if feat_list is None or not feat_list.FeatureRecord:
        return
    records = list(feat_list.FeatureRecord)
    indexed = sorted(enumerate(records), key=lambda item: item[1].FeatureTag)
    old_to_new = {old_idx: new_idx for new_idx, (old_idx, _) in enumerate(indexed)}
    tags_sorted = all(old_idx == new_idx for new_idx, (old_idx, _) in enumerate(indexed))
    if not tags_sorted:
        feat_list.FeatureRecord = [rec for _, rec in indexed]
        feat_list.FeatureCount = len(feat_list.FeatureRecord)

    script_list = getattr(table, "ScriptList", None)
    if script_list is None:
        return

    def _remap_lang_sys(lang_sys: Any) -> None:
        if lang_sys is None:
            return
        if lang_sys.ReqFeatureIndex != 0xFFFF and lang_sys.ReqFeatureIndex in old_to_new:
            lang_sys.ReqFeatureIndex = old_to_new[lang_sys.ReqFeatureIndex]
        if lang_sys.FeatureIndex:
            lang_sys.FeatureIndex = sorted(old_to_new[idx] for idx in lang_sys.FeatureIndex)
            lang_sys.FeatureCount = len(lang_sys.FeatureIndex)

    for script_rec in script_list.ScriptRecord:
        script = script_rec.Script
        _remap_lang_sys(script.DefaultLangSys)
        for lang_rec in script.LangSysRecord:
            _remap_lang_sys(lang_rec.LangSys)


def ensure_gsub_feature(font: TTFont, feature_tag: str, mapping: dict[str, str]) -> None:
    """Append a SingleSubst lookup registered under feature_tag across all scripts."""
    if not mapping:
        return
    if "GSUB" not in font:
        font["GSUB"] = _init_ot_layout_table("GSUB")
    gsub = font["GSUB"].table
    subtable = otTables.SingleSubst()
    subtable.mapping = dict(mapping)
    lookup = otTables.Lookup()
    lookup.LookupType = 1
    lookup.LookupFlag = 0
    lookup.SubTable = [subtable]
    lookup.SubTableCount = 1
    lookup_index = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(lookup)
    gsub.LookupList.LookupCount = len(gsub.LookupList.Lookup)
    existing_idx: int | None = None
    for idx, rec in enumerate(gsub.FeatureList.FeatureRecord):
        if rec.FeatureTag == feature_tag:
            existing_idx = idx
            break

    if existing_idx is not None:
        existing_feat = gsub.FeatureList.FeatureRecord[existing_idx].Feature
        if lookup_index not in existing_feat.LookupListIndex:
            existing_feat.LookupListIndex.append(lookup_index)
            existing_feat.LookupCount = len(existing_feat.LookupListIndex)
        feature_index = existing_idx
    else:
        feature = otTables.Feature()
        feature.FeatureParams = None
        feature.LookupListIndex = [lookup_index]
        feature.LookupCount = 1
        f_rec = otTables.FeatureRecord()
        f_rec.FeatureTag = feature_tag
        f_rec.Feature = feature
        feature_index = len(gsub.FeatureList.FeatureRecord)
        gsub.FeatureList.FeatureRecord.append(f_rec)
        gsub.FeatureList.FeatureCount = len(gsub.FeatureList.FeatureRecord)

    if gsub.ScriptList is not None:
        for script_rec in gsub.ScriptList.ScriptRecord:
            script = script_rec.Script
            if (
                script.DefaultLangSys is not None
                and feature_index not in script.DefaultLangSys.FeatureIndex
            ):
                script.DefaultLangSys.FeatureIndex.append(feature_index)
                script.DefaultLangSys.FeatureCount = len(script.DefaultLangSys.FeatureIndex)
            for lang_rec in script.LangSysRecord:
                if feature_index not in lang_rec.LangSys.FeatureIndex:
                    lang_rec.LangSys.FeatureIndex.append(feature_index)
                    lang_rec.LangSys.FeatureCount = len(lang_rec.LangSys.FeatureIndex)
    sort_feature_list(gsub)


def add_gpos_kern_pair(font: TTFont, first: str, second: str, delta_x: int) -> None:
    """Append a GPOS PairPos Format 1 kern lookup for (first, second)."""
    if delta_x == 0:
        return
    if "GPOS" not in font:
        font["GPOS"] = _init_ot_layout_table("GPOS")
    gpos = font["GPOS"].table
    pvr = otTables.PairValueRecord()
    pvr.SecondGlyph = second
    v1 = otTables.ValueRecord()
    v1.XAdvance = int(delta_x)
    pvr.Value1 = v1
    pvr.Value2 = None
    pair_set = otTables.PairSet()
    pair_set.PairValueRecord = [pvr]
    pair_set.PairValueCount = 1
    cov = otTables.Coverage()
    cov.glyphs = [first]
    sub = otTables.PairPos()
    sub.Format = 1
    sub.Coverage = cov
    sub.ValueFormat1 = 0x0004
    sub.ValueFormat2 = 0x0000
    sub.PairSet = [pair_set]
    sub.PairSetCount = 1
    lookup = otTables.Lookup()
    lookup.LookupType = 2
    lookup.LookupFlag = 0
    lookup.SubTable = [sub]
    lookup.SubTableCount = 1
    lookup_index = len(gpos.LookupList.Lookup)
    gpos.LookupList.Lookup.append(lookup)
    gpos.LookupList.LookupCount = len(gpos.LookupList.Lookup)
    kern_rec = next(
        (rec for rec in gpos.FeatureList.FeatureRecord if rec.FeatureTag == "kern"),
        None,
    )
    if kern_rec is not None:
        kern_rec.Feature.LookupListIndex.append(lookup_index)
        kern_rec.Feature.LookupCount = len(kern_rec.Feature.LookupListIndex)
    else:
        feature = otTables.Feature()
        feature.FeatureParams = None
        feature.LookupListIndex = [lookup_index]
        feature.LookupCount = 1
        rec = otTables.FeatureRecord()
        rec.FeatureTag = "kern"
        rec.Feature = feature
        feat_index = len(gpos.FeatureList.FeatureRecord)
        gpos.FeatureList.FeatureRecord.append(rec)
        gpos.FeatureList.FeatureCount = len(gpos.FeatureList.FeatureRecord)
        if gpos.ScriptList is not None:
            for script_rec in gpos.ScriptList.ScriptRecord:
                script = script_rec.Script
                if script.DefaultLangSys is not None:
                    script.DefaultLangSys.FeatureIndex.append(feat_index)
                    script.DefaultLangSys.FeatureCount = len(script.DefaultLangSys.FeatureIndex)
                for lang_rec in script.LangSysRecord:
                    lang_rec.LangSys.FeatureIndex.append(feat_index)
                    lang_rec.LangSys.FeatureCount = len(lang_rec.LangSys.FeatureIndex)
        sort_feature_list(gpos)
