#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Equivalence of a dumped XML file with the reviewed snapshot, narrowed to the formatting the
platform is known to change on re-serialisation.

Case TASK-123125847 (Form.xml): 17 extra tabs in inter-element indentation and 3 LF -> CRLF,
everything else identical. Byte hashes of the reviewed sources and of the snapshot are NOT
affected: this only compares a dump with the snapshot bytes.

The comparison is lexical, on the documents as written (not on a parsed tree), and allows
exactly two differences:
1. line ends: CRLF in one document where the other has LF (a lone CR is not normalised);
2. inside the root element, a whitespace-only text run between two pieces of markup may differ
   in its spaces and tabs only — the same number of line feeds — when its parent element has at
   least one child element, no non-whitespace text of its own (no mixed content) and is not in
   xml:space="preserve" scope (the attribute and its value as decoded by the XML parser,
   inherited until an element sets "default").
A UTF-8 BOM is ignored. Everything else must be identical character for character: every tag
with its attributes, their order, quoting and the namespace declarations it carries (so moving a
declaration to another element differs), the XML declaration, comments and processing
instructions inside and outside the root, CDATA, entity and character references, text of leaf
elements and all text of mixed content (including a single space).
Not confirmable -> not equal: a document that is not strict UTF-8 (UTF-16 and other encodings,
an encoding declaration other than UTF-8), a DOCTYPE or entity declaration, a document that is
not well-formed, markup the lexer does not recognise.
"""
import io
import re
import xml.etree.ElementTree as ET

_MARKUP = re.compile(
    r"<!--.*?-->"                                   # comment
    r"|<\?.*?\?>"                                   # declaration / processing instruction
    r"|<!\[CDATA\[.*?\]\]>"                         # CDATA
    r"|<!"                                          # DOCTYPE / declarations: refused below
    r"|</?[^\s<>!?/=\"']+(?:[^<>\"']|\"[^\"]*\"|'[^']*')*/?>",   # start / end / empty tag
    re.S)
_NAME = re.compile(r"</?([^\s<>/=\"']+)")
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_ENCODING = re.compile(r"^<\?xml[^>]*?\sencoding\s*=\s*([\"'])(.*?)\1", re.S)


class NotConfirmable(ValueError):
    pass


def _decode(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in data:
        raise NotConfirmable("кодировка не UTF-8 (UTF-16/NUL): эквивалентность не подтверждается")
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise NotConfirmable("файл не в строгом UTF-8: эквивалентность не подтверждается") from None
    m = _ENCODING.match(text)
    if m and m.group(2).strip().lower() not in ("utf-8", "utf8"):
        raise NotConfirmable(f"объявлена кодировка {m.group(2)!r}: эквивалентность не подтверждается")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise NotConfirmable("DOCTYPE/ENTITY: эквивалентность не подтверждается")
    return text.replace("\r\n", "\n")


def _xml_space(data: bytes) -> list:
    """The xml:space attribute of every element in document order, as the XML parser decoded it
    (character and entity references resolved, the attribute itself — not text inside another
    attribute's value). None when the element does not carry it. Also proves well-formedness
    (no DTD: entities cannot expand)."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return [el.attrib.get(XML_SPACE) for _, el in ET.iterparse(io.BytesIO(data), events=("start",))]
    except ET.ParseError as exc:
        raise NotConfirmable(f"XML не разбирается: {exc}") from None


def _tokens(text: str) -> list:
    """[(kind, value)]: kind 'm' markup, 't' text. Refuses anything the lexer does not cover."""
    out, pos = [], 0
    for m in _MARKUP.finditer(text):
        if m.start() != pos:
            chunk = text[pos:m.start()]
            if "<" in chunk:
                raise NotConfirmable("разметка не распознана: эквивалентность не подтверждается")
            out.append(("t", chunk))
        if m.group(0) == "<!":
            raise NotConfirmable("объявление <! не поддерживается: эквивалентность не подтверждается")
        out.append(("m", m.group(0)))
        pos = m.end()
    if pos != len(text):
        if "<" in text[pos:]:
            raise NotConfirmable("разметка не распознана: эквивалентность не подтверждается")
        out.append(("t", text[pos:]))
    return out


def _is_ws(s: str) -> bool:
    return s != "" and s.strip(" \t\n") == ""


def _tag_kind(tok: str) -> str:
    if tok.startswith("<!--") or tok.startswith("<?") or tok.startswith("<![CDATA["):
        return "other"
    if tok.startswith("</"):
        return "end"
    return "empty" if tok.endswith("/>") else "start"


def _elements(tokens: list, other: list) -> dict:
    """For every start-tag index: whether its element has child elements and whether it has
    non-whitespace (or CDATA / reference) text of its own in either document."""
    info, stack = {}, []
    for i, (kind, value) in enumerate(tokens):
        if kind == "t":
            if stack and not (_is_ws(value) and _is_ws(other[i][1])):
                info[stack[-1]]["mixed"] = True
            continue
        k = _tag_kind(value)
        if k == "other":
            if stack and value.startswith("<![CDATA["):
                info[stack[-1]]["mixed"] = True
            continue
        if stack and k in ("start", "empty"):
            info[stack[-1]]["children"] = True
        if k == "start":
            info[i] = {"children": False, "mixed": False}
            stack.append(i)
        elif k == "end":
            stack.pop()
    return info


def equivalent(source: bytes, dumped: bytes):
    """(equal, reason, stats). equal only when the documents differ in the allowed formatting
    alone; anything not confirmable is reported as not equal with the reason."""
    stats = {"whitespace": 0, "crlf": 0}
    try:
        stats["crlf"] = abs(source.count(b"\r\n") - dumped.count(b"\r\n"))
        a, b = _decode(source), _decode(dumped)
        spaces, spaces_b = _xml_space(source), _xml_space(dumped)
        ta, tb = _tokens(a), _tokens(b)
    except NotConfirmable as exc:
        return False, str(exc), stats
    if len(ta) != len(tb):
        return False, f"число узлов разметки/текста {len(ta)} != {len(tb)}", stats
    for i, ((ka, va), (kb, vb)) in enumerate(zip(ta, tb)):
        if ka != kb:
            return False, f"узел {i}: разметка против текста", stats
        if ka == "m" and va != vb:
            name = (_NAME.match(va) or _NAME.match(vb))
            return False, f"узел {i} ({name.group(1) if name else va[:20]}): разметка различается", stats
    if spaces != spaces_b:
        return False, "xml:space различается", stats
    elements = sum(1 for kind, v in ta if kind == "m" and _tag_kind(v) in ("start", "empty"))
    if elements != len(spaces):
        return False, f"теги ({elements}) не сопоставлены с элементами парсера ({len(spaces)}): " \
                      "эквивалентность не подтверждается", stats
    info = _elements(ta, tb)
    element = 0                                      # index into spaces: start/empty tags in order
    stack = []                                       # [(start index, preserve)]
    for i, ((kind, va), (_, vb)) in enumerate(zip(ta, tb)):
        if kind == "m":
            k = _tag_kind(va)
            if k in ("start", "empty"):
                value = spaces[element]
                element += 1
            if k == "start":
                preserve = stack[-1][1] if stack else False
                preserve = {"preserve": True, "default": False}.get(value, preserve)   # inherited otherwise
                stack.append((i, preserve))
            elif k == "end":
                stack.pop()
            continue
        if va == vb:
            continue
        where = f"узел {i}"
        if not stack:
            return False, f"{where}: текст вне корневого элемента различается", stats
        start, preserve = stack[-1]
        el = info[start]
        if not (_is_ws(va) and _is_ws(vb)):
            return False, f"{where}: текст различается", stats
        if preserve:
            return False, f"{where}: пробелы в области xml:space=\"preserve\" различаются", stats
        if el["mixed"] or not el["children"]:
            return False, f"{where}: пробелы в тексте элемента (смешанное содержимое/лист) различаются", stats
        if va.count("\n") != vb.count("\n"):
            return False, f"{where}: число переводов строк в отступе различается", stats
        stats["whitespace"] += 1
    return True, "", stats
