from __future__ import annotations

import hashlib
import io
import re
import stat
import tempfile
import zipfile
import zlib
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from xml.sax.saxutils import escape, quoteattr

import httpx
from lxml import etree

from ._http import MAX_DOWNLOAD_BYTES, CacheMode
from .download import download_document

_MAX_ZIP_MEMBERS, _MAX_SCALE, _CHUNK = 1024, 100, 64 * 1024
_XBRLI, _XBRLDI = "http://www.xbrl.org/2003/instance", "http://xbrl.org/2006/xbrldi"
_XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_DATE_SEG_RE = re.compile(r"(?<=/)\d{4}-\d{2}-\d{2}(?=/|$)")
_PERIOD_KEYS = {f"{{{_XBRLI}}}instant": "instant", f"{{{_XBRLI}}}startDate": "start_date", f"{{{_XBRLI}}}endDate": "end_date"}
_EXPLICIT_TAG, _TYPED_TAG = f"{{{_XBRLDI}}}explicitMember", f"{{{_XBRLDI}}}typedMember"
_BLOCK_TAGS = frozenset({"article", "br", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "p", "section", "table", "td", "th", "tr"})
_ZERO_FMTS = frozenset({"fixed-zero", "zerodash", "numdash"})
_COMMA_FMTS = frozenset({"num-comma-decimal", "numcommadecimal", "numspacecomma"})
_DOT_FMTS = frozenset({"num-dot-decimal", "numdotdecimal", "numspacedot"})
HTML_MEDIA_TYPES = frozenset({"application/xhtml+xml", "text/html"})
ZIP_MEDIA_TYPES = frozenset({"application/zip", "application/x-zip-compressed"})
_XBRL_MEDIA_TYPES = HTML_MEDIA_TYPES | ZIP_MEDIA_TYPES | frozenset({"application/xml", "text/xml"})


class XbrlError(ValueError):
    """An ESEF/iXBRL document or archive could not be loaded safely."""


def read_capped_bytes(path: Path, *, max_bytes: int = MAX_DOWNLOAD_BYTES) -> tuple[bytes, str]:
    buf, digest = bytearray(), hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(min(_CHUNK, max(1, max_bytes - len(buf) + 1))):
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise XbrlError("document exceeds the maximum size")
            digest.update(chunk)
    return bytes(buf), digest.hexdigest()


def extract_report_from_zip(raw: bytes, *, max_bytes: int = MAX_DOWNLOAD_BYTES, max_members: int = _MAX_ZIP_MEMBERS) -> bytes:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise XbrlError("invalid ZIP archive") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > max_members:
            raise XbrlError("ZIP archive exceeds maximum member count")
        candidates: list[tuple[bool, int, str, zipfile.ZipInfo]] = []
        for info in infos:
            name, norm = info.filename, info.filename.replace("\\", "/")
            parts = PurePosixPath(norm).parts
            if "\x00" in name or name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name) or ".." in parts:
                raise XbrlError(f"unsafe ZIP member path: {name}")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise XbrlError(f"ZIP symlink member is not allowed: {name}")
            if not info.is_dir() and (not parts or parts[0] != "__MACOSX") and norm.casefold().endswith((".xhtml", ".html")):
                candidates.append((any(p.casefold() == "reports" for p in parts[:-1]), info.file_size, norm, info))
        if not candidates:
            raise XbrlError("ZIP archive contains no .xhtml or .html report")
        chosen = max(candidates, key=lambda item: (item[0], item[1], item[2]))[3]
        if chosen.flag_bits & 0x1:
            raise XbrlError("encrypted ZIP members are not supported")
        if chosen.file_size > max_bytes:
            raise XbrlError("ZIP report exceeds the maximum decompressed size")
        out = bytearray()
        try:
            with archive.open(chosen) as stream:
                while chunk := stream.read(min(_CHUNK, max(1, max_bytes - len(out) + 1))):
                    out.extend(chunk)
                    if len(out) > max_bytes:
                        raise XbrlError("ZIP report exceeds the maximum decompressed size")
        except (zipfile.BadZipFile, RuntimeError, zlib.error) as exc:
            raise XbrlError(f"failed to read ZIP report: {exc}") from exc
        return bytes(out)


def is_zip_bytes(raw: bytes, *, path: Path | None = None) -> bool:
    return (path is not None and path.suffix.casefold() in {".zip", ".xbri"}) or raw[:4] in _ZIP_MAGICS


def load_report_bytes(source: bytes | Path, *, max_bytes: int = MAX_DOWNLOAD_BYTES, is_zip: bool | None = None) -> tuple[bytes, str]:
    if isinstance(source, Path):
        raw, sha256 = read_capped_bytes(source, max_bytes=max_bytes)
        zip_flag = is_zip_bytes(raw, path=source) if is_zip is None else is_zip
    else:
        if len(source) > max_bytes:
            raise XbrlError("document exceeds the maximum size")
        raw, sha256 = source, hashlib.sha256(source).hexdigest()
        zip_flag = is_zip_bytes(raw) if is_zip is None else is_zip
    return (extract_report_from_zip(raw, max_bytes=max_bytes) if zip_flag else raw), sha256


def _ix_local(tag: object) -> str | None:
    if isinstance(tag, str) and tag.startswith("{http://www.xbrl.org/"):
        ns, _, local = tag[1:].partition("}")
        return local if ns.endswith("/inlineXBRL") else None
    return None


def _clean(elem: etree._Element) -> str:
    return " ".join("".join(elem.itertext()).split())


def _normalize_ns(uri: str, *, normalize_dates: bool) -> str:
    return _DATE_SEG_RE.sub("<date>", uri) if normalize_dates else uri


def _resolve_qname(qname: str, nsmap: dict[str | None, str], *, normalize_dates: bool = False) -> str:
    qname = qname.strip()
    prefix, sep, local = qname.partition(":")
    uri = nsmap.get(prefix if sep else None)
    return f"{{{_normalize_ns(uri, normalize_dates=normalize_dates)}}}{local if sep else qname}" if uri else qname


def _canonical_xml(elem: etree._Element, *, normalize_dates: bool = False) -> str:
    tag = elem.tag
    if normalize_dates and isinstance(tag, str) and tag.startswith("{"):
        uri, _, local = tag[1:].partition("}")
        tag = f"{{{_normalize_ns(uri, normalize_dates=True)}}}{local}"
    attrs = "".join(f" {k}={quoteattr(v)}" for k, v in sorted(elem.attrib.items()))
    inner = escape(elem.text or "") + "".join(
        (_canonical_xml(c, normalize_dates=normalize_dates) if isinstance(c.tag, str) else "")
        + escape(c.tail or "")
        for c in elem
    )
    return f"<{tag}{attrs}>{inner}</{tag}>"


def _collect_text(node: etree._Element, parts: list[str], *, block_breaks: bool = False) -> None:
    if node.text:
        parts.append(node.text)
    for child in node:
        if isinstance(child.tag, str) and _ix_local(child.tag) != "exclude":
            brk = block_breaks and child.tag.rsplit("}", 1)[-1].casefold() in _BLOCK_TAGS
            if brk:
                parts.append(" ")
            _collect_text(child, parts, block_breaks=block_breaks)
            if brk:
                parts.append(" ")
        if child.tail:
            parts.append(child.tail)


def _text(elem: etree._Element, *, block_breaks: bool = False) -> str:
    parts: list[str] = []
    _collect_text(elem, parts, block_breaks=block_breaks)
    return " ".join("".join(parts).split())


def _typed_value(el: etree._Element, *, normalize_dates: bool = False) -> str:
    children = [c for c in el if isinstance(c.tag, str)]
    return "".join(_canonical_xml(c, normalize_dates=normalize_dates) for c in children) if children else _clean(el)


def _parse_context(ctx: etree._Element) -> tuple[dict[str, object], dict[str, str], tuple[tuple[str, str], ...]]:
    period: dict[str, object] = {}
    if (p_el := ctx.find(f"{{{_XBRLI}}}period")) is not None:
        for c in p_el:
            if key := _PERIOD_KEYS.get(c.tag):
                period[key] = _clean(c)
            elif c.tag == f"{{{_XBRLI}}}forever":
                period["forever"] = True
    dims: dict[str, str] = {}
    canon_dims: list[tuple[str, str]] = []
    for el in ctx.iter():
        if el.tag not in {_EXPLICIT_TAG, _TYPED_TAG} or not (dim := el.get("dimension")):
            continue
        c_dim = _resolve_qname(dim, el.nsmap, normalize_dates=True)
        if el.tag == _EXPLICIT_TAG:
            val = _clean(el)
            dims[dim] = val
            canon_dims.append((c_dim, _resolve_qname(val, el.nsmap, normalize_dates=True)))
        else:
            dims[dim] = _typed_value(el)
            canon_dims.append((c_dim, _typed_value(el, normalize_dates=True)))
    return period, dict(sorted(dims.items())), tuple(sorted(canon_dims))


def _parse_unit(unit: etree._Element) -> str:
    m = f"{{{_XBRLI}}}measure"
    if (div := unit.find(f"{{{_XBRLI}}}divide")) is not None:
        num = [_clean(x) for x in div.findall(f"{{{_XBRLI}}}unitNumerator/{m}")]
        den = [_clean(x) for x in div.findall(f"{{{_XBRLI}}}unitDenominator/{m}")]
        if num or den:
            return f"{'*'.join(num)}/{'*'.join(den)}"
    return "*".join(_clean(x) for x in unit.findall(m))


def _parse_decimal(raw: str, fmt_attr: str | None, scale: int | None, sign: str | None) -> str | None:
    fmt = (fmt_attr or "").rsplit(":", 1)[-1].strip().casefold()
    if fmt in _ZERO_FMTS:
        return "0"
    if fmt in _COMMA_FMTS:
        cleaned = re.sub(r"[\s.]+", "", raw).replace(",", ".")
    elif fmt in _DOT_FMTS:
        cleaned = re.sub(r"[\s,]+", "", raw)
    elif not fmt:
        cleaned = re.sub(r"\s+", "", raw)
    else:
        return None
    try:
        num = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not num.is_finite() or (scale and abs(scale) > _MAX_SCALE):
        return None
    tup = num.as_tuple()
    digits = "".join(str(d) for d in tup.digits).lstrip("0")
    if not digits:
        return "0"
    exp = int(tup.exponent) + (scale or 0)
    if abs(exp) > _MAX_SCALE * 2:
        return None
    prefix = "-" if bool(tup.sign) ^ (sign == "-") else ""
    if exp >= 0:
        return f"{prefix}{digits}{'0' * exp}"
    shift = len(digits) + exp
    if shift > 0:
        frac = digits[shift:].rstrip("0")
        return f"{prefix}{digits[:shift]}" + (f".{frac}" if frac else "")
    return f"{prefix}0.{('0' * (-shift) + digits).rstrip('0')}"


def _continuation_text(elem: etree._Element, conts: dict[str, etree._Element]) -> str:
    parts: list[str] = []
    _collect_text(elem, parts, block_breaks=True)
    seen, next_id = ({eid} if (eid := elem.get("id")) else set()), elem.get("continuedAt")
    while next_id and next_id not in seen:
        seen.add(next_id)
        if (cont := conts.get(next_id)) is None:
            break
        _collect_text(cont, parts, block_breaks=True)
        next_id = cont.get("continuedAt")
    return " ".join("".join(parts).split())


def extract_facts(
    source: bytes | Path, *, document_sha256: str | None = None, concept: str | None = None, kind: str | None = None, is_zip: bool | None = None, include_identity: bool = False
) -> list[dict[str, object]]:
    if document_sha256 is not None and isinstance(source, bytes):
        if len(source) > MAX_DOWNLOAD_BYTES:
            raise XbrlError("document exceeds the maximum size")
        zip_flag = is_zip_bytes(source) if is_zip is None else is_zip
        report_bytes, sha256 = (extract_report_from_zip(source) if zip_flag else source), document_sha256
    else:
        report_bytes, computed_sha = load_report_bytes(source, is_zip=is_zip)
        sha256 = document_sha256 or computed_sha
    try:
        root = etree.fromstring(report_bytes, etree.XMLParser(huge_tree=True, no_network=True, resolve_entities=False))
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise XbrlError("document is not valid XML/XHTML") from exc
    contexts: dict[str, tuple[dict[str, object], dict[str, str], tuple[tuple[str, str], ...]]] = {}
    units, conts, fact_elems = {}, {}, []
    for elem in root.iter():
        local = _ix_local(elem.tag)
        if local == "resources":
            for c in elem:
                if c.tag == f"{{{_XBRLI}}}context" and (cid := c.get("id")):
                    contexts[cid] = _parse_context(c)
                elif c.tag == f"{{{_XBRLI}}}unit" and (uid := c.get("id")):
                    units[uid] = _parse_unit(c)
        elif local == "continuation" and (cid := elem.get("id")):
            conts[cid] = elem
        elif local in {"nonFraction", "nonNumeric"}:
            fact_elems.append(("numeric" if local == "nonFraction" else "block", elem))
    needle, facts = concept.casefold() if concept else None, []
    for fact_kind, elem in fact_elems:
        if (kind and fact_kind != kind) or not (name := elem.get("name")) or (needle and needle not in name.casefold()):
            continue
        ctx_id, is_nil = elem.get("contextRef"), elem.get(_XSI_NIL) in {"true", "1"}
        period, dimensions, canon_dims = contexts.get(ctx_id or "", ({}, {}, ()))
        fact: dict[str, object] = {"kind": fact_kind, "concept": name, "context_id": ctx_id, "period": dict(period), "dimensions": dict(dimensions), "element_id": elem.get("id"), "document_sha256": sha256}
        if include_identity:
            fact["_identity"] = (_resolve_qname(name, elem.nsmap, normalize_dates=True), canon_dims)
        if fact_kind == "numeric":
            raw_text, scale_raw, unit_ref = _text(elem), elem.get("scale"), elem.get("unitRef")
            scale_int = int(scale_raw) if scale_raw is not None and re.fullmatch(r"[+-]?\d+", scale_raw.strip()) else None
            bad = is_nil or (scale_raw is not None and scale_int is None)
            fact.update(unit=units.get(unit_ref, unit_ref) if unit_ref else None, raw_text=raw_text, value=None if bad else _parse_decimal(raw_text, elem.get("format"), scale_int, elem.get("sign")), decimals=elem.get("decimals"), scale=scale_int)
        else:
            fact["text"] = "" if is_nil else _continuation_text(elem, conts)
        facts.append(fact)
    return facts


def extract_facts_from_url(
    url: str, *, concept: str | None = None, kind: str | None = None, cache_mode: CacheMode | str = CacheMode.off, cache_dir: Path | None = None, transport: httpx.BaseTransport | None = None
) -> list[dict[str, object]]:
    with tempfile.TemporaryDirectory() as temporary:
        dest = Path(temporary) / "filing"
        prov = download_document(url, dest, cache_mode=cache_mode, cache_dir=cache_dir, transport=transport)
        media = str(prov.get("content_type") or "").split(";", 1)[0].strip().casefold()
        if media and media not in _XBRL_MEDIA_TYPES:
            raise XbrlError(f"unsupported content type: {prov.get('content_type')}")
        raw = dest.read_bytes()
        is_zip = media in ZIP_MEDIA_TYPES if media else is_zip_bytes(raw)
        report = extract_report_from_zip(raw) if is_zip else raw
        return extract_facts(report, document_sha256=str(prov["sha256"]), concept=concept, kind=kind, is_zip=False)
