#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Point check of the main configuration: XML dumps that differ only in insignificant formatting.

TASK 123125847: the platform re-serialised a Form.xml (17 tabs added in inter-element indentation,
3 LF -> CRLF); 320 elements, attributes, child order and the query text identical. Fictional,
anonymised fixtures below. Only those two changes are accepted. Negative cases: the query text, a
field, the order of elements and attributes, leaf and mixed-content whitespace, xml:space, a
namespace declaration moved to another element, comments and PIs outside the root, UTF-16 and
DOCTYPE, other encodings, line feeds added to indentation, a lone CR. The byte hashes of reviewed
sources and of the snapshot stay byte-wise (read_snapshot), only the dump comparison is relaxed.
"""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_apply  # noqa: E402
from xml_equivalence import equivalent  # noqa: E402

FORM = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" xmlns:v8="http://v8.1c.ru/8.1/data/core" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="2.16">\n'
    '\t<AutoCommandBar name="ФормаКоманднаяПанель" id="-1"/>\n'
    '\t<ChildItems>\n'
    '\t\t<Table name="Список" id="1">\n'
    '\t\t\t<DataPath>Список</DataPath>\n'
    '\t\t\t<ChildItems>\n'
    '\t\t\t\t<LabelField name="Наименование" id="4">\n'
    '\t\t\t\t\t<DataPath>Список.Наименование</DataPath>\n'
    '\t\t\t\t</LabelField>\n'
    '\t\t\t\t<LabelField name="Код" id="7">\n'
    '\t\t\t\t\t<DataPath>Список.Код</DataPath>\n'
    '\t\t\t\t</LabelField>\n'
    '\t\t\t</ChildItems>\n'
    '\t\t</Table>\n'
    '\t</ChildItems>\n'
    '\t<Attributes>\n'
    '\t\t<Attribute name="Список" id="1">\n'
    '\t\t\t<Type><v8:Type>cfg:DynamicList</v8:Type></Type>\n'
    '\t\t\t<Settings xsi:type="DynamicList">\n'
    '\t\t\t\t<ManualQuery>true</ManualQuery>\n'
    '\t\t\t\t<QueryText>ВЫБРАТЬ\n'
    '\tСправочник.Ссылка КАК Ссылка,\n'
    '\tСправочник.Наименование КАК Наименование\n'
    'ИЗ\n'
    '\tСправочник.Номенклатура КАК Справочник\n'
    'ГДЕ\n'
    '\tСправочник.Код = "000001"</QueryText>\n'
    '\t\t\t\t<Title xml:space="preserve">  Список  </Title>\n'
    '\t\t\t</Settings>\n'
    '\t\t</Attribute>\n'
    '\t</Attributes>\n'
    '</Form>\n')


def reformatted(text: str) -> bytes:
    """As the platform re-serialised it: extra tabs only in inter-element indentation (17), three
    LF -> CRLF line ends (one of them inside the query text) and a BOM."""
    lines = text.split('\n')
    out, tabs = [], 0
    for line in lines:
        stripped = line.lstrip('\t')
        indented = line.startswith('\t') and stripped.startswith('<') and tabs < 17
        if indented:
            line, tabs = '\t' + line, tabs + 1
        out.append(line)
    assert tabs == 17, tabs
    body = '\n'.join(out)
    body = body.replace('<DataPath>Список</DataPath>\n', '<DataPath>Список</DataPath>\r\n', 1)
    body = body.replace('КАК Ссылка,\n', 'КАК Ссылка,\r\n', 1)              # inside the query text
    body = body.replace('</Attributes>\n', '</Attributes>\r\n', 1)
    return b'\xef\xbb\xbf' + body.encode('utf-8')


class XmlEquivalence(unittest.TestCase):
    source = FORM.encode('utf-8')

    def test_platform_reformatting_is_equivalent(self):
        same, reason, stats = equivalent(self.source, reformatted(FORM))
        self.assertTrue(same, reason)
        self.assertEqual(stats['whitespace'], 17)
        self.assertEqual(stats['crlf'], 3)
        self.assertNotEqual(hashlib.sha256(self.source).digest(), hashlib.sha256(reformatted(FORM)).digest())

    def assertDifferent(self, changed: str, *, keep_format=False, source=None):
        data = changed.encode('utf-8') if keep_format else reformatted(changed)
        same, reason, _ = equivalent(self.source if source is None else source.encode('utf-8'), data)
        self.assertFalse(same, 'a significant change was accepted')
        self.assertTrue(reason)
        return reason

    def test_changed_query_text_is_rejected(self):
        self.assertIn('текст', self.assertDifferent(FORM.replace('"000001"', '"000002"')))

    def test_whitespace_inside_the_query_text_is_significant(self):
        self.assertDifferent(FORM.replace('\tСправочник.Наименование КАК', '\t\tСправочник.Наименование КАК'))

    def test_changed_field_is_rejected(self):
        self.assertDifferent(FORM.replace('<DataPath>Список.Код</DataPath>', '<DataPath>Список.Артикул</DataPath>'))

    def test_changed_attribute_value_is_rejected(self):
        self.assertIn('разметка различается', self.assertDifferent(FORM.replace('name="Код" id="7"', 'name="Код" id="8"')))

    def test_swapped_order_of_elements_is_rejected(self):
        a = ('\t\t\t\t<LabelField name="Наименование" id="4">\n'
             '\t\t\t\t\t<DataPath>Список.Наименование</DataPath>\n'
             '\t\t\t\t</LabelField>\n')
        b = ('\t\t\t\t<LabelField name="Код" id="7">\n'
             '\t\t\t\t\t<DataPath>Список.Код</DataPath>\n'
             '\t\t\t\t</LabelField>\n')
        self.assertDifferent(FORM.replace(a + b, b + a))

    def test_added_element_is_rejected(self):
        self.assertIn('число узлов', self.assertDifferent(FORM.replace(
            '\t\t\t\t<ManualQuery>true</ManualQuery>\n',
            '\t\t\t\t<ManualQuery>true</ManualQuery>\n\t\t\t\t<AutoFill>false</AutoFill>\n')))

    def test_xml_space_preserve_keeps_whitespace_significant(self):
        self.assertDifferent(FORM.replace('>  Список  </Title>', '> Список  </Title>'))

    def test_namespace_prefix_change_is_rejected(self):
        self.assertDifferent(FORM.replace('xmlns:v8=', 'xmlns:v9=').replace('<v8:Type>', '<v9:Type>')
                             .replace('</v8:Type>', '</v9:Type>'))

    def test_comment_and_text_between_elements_are_significant(self):
        self.assertDifferent(FORM.replace('\t<ChildItems>\n', '\t<!-- x -->\n\t<ChildItems>\n', 1))
        self.assertDifferent(FORM.replace('\t<Attributes>\n', '\tx<Attributes>\n', 1))

    def test_doctype_is_never_compared_semantically(self):
        with_dtd = FORM.replace('<Form ', '<!DOCTYPE Form>\n<Form ', 1)
        same, reason, _ = equivalent(with_dtd.encode('utf-8'), with_dtd.encode('utf-8'))
        self.assertFalse(same)
        self.assertIn('DOCTYPE', reason)

    # --- independently found false equalities of the first version ------------------------------
    def test_namespace_declaration_moved_to_another_element_is_rejected(self):
        moved = (FORM.replace(' xmlns:v8="http://v8.1c.ru/8.1/data/core"', '', 1)
                 .replace('<Type><v8:Type>', '<Type xmlns:v8="http://v8.1c.ru/8.1/data/core"><v8:Type>', 1))
        self.assertIn('разметка различается', self.assertDifferent(moved))
        xsi = ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'     # same order of start-ns events,
        narrowed = FORM.replace(xsi, '', 1).replace('<Settings xsi:type', '<Settings' + xsi + ' xsi:type', 1)
        self.assertIn('разметка различается', self.assertDifferent(narrowed))   # narrower scope

    def test_comment_outside_the_root_is_compared(self):
        src = FORM + '<!-- снимок -->\n'
        self.assertTrue(equivalent(src.encode('utf-8'), reformatted(src))[0])          # unchanged: equal
        self.assertIn('разметка различается', self.assertDifferent(FORM + '<!-- выгрузка -->\n', source=src))

    def test_processing_instruction_outside_the_root_is_compared(self):
        src = FORM.replace('<Form ', '<?marker a?>\n<Form ', 1)
        self.assertTrue(equivalent(src.encode('utf-8'), reformatted(src))[0])
        self.assertIn('разметка различается',
                      self.assertDifferent(FORM.replace('<Form ', '<?marker b?>\n<Form ', 1), source=src))

    MIXED = ('<?xml version="1.0" encoding="UTF-8"?>\n<Root>\n\t<Note>Итого: <b>10</b> <i>шт.</i></Note>\n'
             '\t<Pair><b>1</b> <i>2</i></Pair>\n</Root>\n')

    def test_space_removed_in_mixed_text_is_rejected(self):
        src = self.MIXED.encode('utf-8')
        self.assertFalse(equivalent(src, self.MIXED.replace('<b>10</b> <i>', '<b>10</b><i>').encode('utf-8'))[0])
        self.assertFalse(equivalent(src, self.MIXED.replace('Итого: <b>', 'Итого:<b>').encode('utf-8'))[0])
        self.assertFalse(equivalent(src, self.MIXED.replace('<b>1</b> <i>', '<b>1</b><i>').encode('utf-8'))[0])
        same, reason, _ = equivalent(src, self.MIXED.replace('<b>10</b> <i>', '<b>10</b>\t<i>').encode('utf-8'))
        self.assertFalse(same)
        self.assertIn('смешанное', reason)

    def test_utf16_is_not_confirmable(self):
        with_dtd = FORM.replace('encoding="UTF-8"', 'encoding="UTF-16"').replace('<Form ', '<!DOCTYPE Form>\n<Form ', 1)
        same, reason, _ = equivalent(with_dtd.encode('utf-16'), reformatted(with_dtd).decode('utf-8-sig').encode('utf-16'))
        self.assertFalse(same)
        self.assertIn('UTF-16', reason)
        plain = FORM.replace('encoding="UTF-8"', 'encoding="UTF-16"')
        self.assertFalse(equivalent(plain.encode('utf-16'), reformatted(plain).decode('utf-8-sig').encode('utf-16'))[0])

    def test_other_declared_encoding_is_not_confirmable(self):
        cp = FORM.replace('encoding="UTF-8"', 'encoding="windows-1251"')
        same, reason, _ = equivalent(cp.encode('cp1251'), reformatted(cp).decode('utf-8-sig').encode('cp1251'))
        self.assertFalse(same)

    def test_only_tabs_and_spaces_of_indentation_may_differ(self):
        self.assertIn('переводов строк', self.assertDifferent(
            FORM.replace('\t<Attributes>\n', '\n\t<Attributes>\n', 1)))           # an extra line feed
        lone_cr = reformatted(FORM).replace(b'</Attributes>\r\n', b'</Attributes>\r', 1)
        self.assertFalse(equivalent(self.source, lone_cr)[0])                          # CR alone is not CRLF
        self.assertIn('вне корневого', self.assertDifferent(FORM + '\n', keep_format=True))

    def test_attribute_order_is_significant(self):
        self.assertIn('разметка различается', self.assertDifferent(
            FORM.replace('name="Код" id="7"', 'id="7" name="Код"')))

    # --- xml:space is taken from the parser, not from the tag text ------------------------------
    @staticmethod
    def _indent_changed(doc: str) -> bool:
        changed = doc.replace('\n\t\t<Item', '\n\t\t\t<Item', 1)
        assert changed != doc
        return equivalent(doc.encode('utf-8'), changed.encode('utf-8'))

    def test_xml_space_with_a_character_reference_is_preserve(self):
        doc = ('<?xml version="1.0" encoding="UTF-8"?>\n<Root>\n\t<Block xml:space="pre&#115;erve">\n'
               '\t\t<Item>1</Item>\n\t\t<Item>2</Item>\n\t</Block>\n</Root>\n')
        same, reason, _ = self._indent_changed(doc)
        self.assertFalse(same)
        self.assertIn('xml:space="preserve"', reason)
        control = doc.replace(' xml:space="pre&#115;erve"', '')         # without it the indent may differ
        self.assertTrue(self._indent_changed(control)[0])

    def test_text_of_another_attribute_does_not_reset_preserve(self):
        doc = ('<?xml version="1.0" encoding="UTF-8"?>\n<Root xml:space="preserve">\n'
               '\t<Block hint=\'x xml:space="default"\'>\n'
               '\t\t<Item>1</Item>\n\t\t<Item>2</Item>\n\t</Block>\n</Root>\n')
        same, reason, _ = self._indent_changed(doc)
        self.assertFalse(same)
        self.assertIn('xml:space="preserve"', reason)
        reset = doc.replace("hint='x xml:space=\"default\"'", 'xml:space="default"')   # the real attribute resets
        self.assertTrue(self._indent_changed(reset)[0])

    def test_whitespace_of_a_leaf_element_is_significant(self):
        src = FORM.replace('<ManualQuery>true</ManualQuery>', '<Hint> </Hint>\n\t\t\t\t<ManualQuery>true</ManualQuery>')
        self.assertIn('лист', self.assertDifferent(src.replace('<Hint> </Hint>', '<Hint>\t</Hint>'), source=src))

    def test_declaration_change_is_rejected(self):
        self.assertIn('разметка различается', self.assertDifferent(FORM.replace('version="1.0"', 'version="1.1"', 1)))


class VerifiedFileComparison(unittest.TestCase):
    """compare_verified_files: the dump against the bytes of the snapshot read (hashes unchanged)."""

    def run_compare(self, dumped: bytes):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = 'Catalogs/Номенклатура/Forms/ФормаСписка/Ext/Form.xml'
            src = root / 'projects/demo/src' / rel
            src.parent.mkdir(parents=True)
            src.write_bytes(FORM.encode('utf-8'))
            blobs = {}
            raw, norm = safe_apply.read_snapshot(root, ['projects/demo/src/' + rel], blobs)
            self.assertEqual(raw['projects/demo/src/' + rel], hashlib.sha256(FORM.encode('utf-8')).hexdigest())
            evidence = root / 'evidence'
            (evidence / 'main' / rel).parent.mkdir(parents=True)
            (evidence / 'main' / rel).write_bytes(dumped)
            return safe_apply.compare_verified_files(norm, 'projects/demo/src', evidence, [rel], blobs)[0]

    def test_reformatted_dump_matches_the_snapshot(self):
        row = self.run_compare(reformatted(FORM))
        self.assertTrue(row['equal'], row)
        self.assertEqual(row['equal_by'], 'xml: only indentation (17 inter-element runs) and line ends (3 CRLF/LF) differ')

    def test_changed_query_in_the_dump_does_not_match(self):
        row = self.run_compare(reformatted(FORM.replace('"000001"', '"000009"')))
        self.assertFalse(row['equal'])
        self.assertIn('текст', row['difference'])

    def test_without_snapshot_bytes_only_normalised_hashes_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = 'Ext/Form.xml'
            (root / 'evidence/main/Ext').mkdir(parents=True)
            (root / 'evidence/main' / rel).write_bytes(reformatted(FORM))
            norm = {'src/' + rel: hashlib.sha256(FORM.encode('utf-8')).hexdigest()}
            row = safe_apply.compare_verified_files(norm, 'src', root / 'evidence', [rel])[0]
            self.assertFalse(row['equal'])

    def test_verification_failure_reasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            ok = {'completed': True, 'steps': [{'step': 'dump-main', 'exit': 0, 'dump_result': 0}]}
            self.assertEqual(safe_apply.verification_failure(evidence, ok, 0, 'platform-finished'), '')
            self.assertIn('verify.json отсутствует', safe_apply.verification_failure(evidence, {}, 0, 'platform-finished'))
            bad = {'completed': False, 'steps': [{'step': 'dump-main', 'exit': 0, 'dump_result': 1}]}
            self.assertIn('completed=false', safe_apply.verification_failure(evidence, bad, 1, 'platform-finished'))
            # TASK-123125847 (installer): exit 0, /DumpResult 0, ok=false, completed=false
            real = {'completed': False, 'steps': [{'step': 'dump-main', 'exit': 0, 'dump_result': 0, 'ok': False}]}
            self.assertIn('ok false', safe_apply.verification_failure(evidence, real, 1, 'platform-finished'))
            self.assertIn('ok false', safe_apply.verification_failure(
                evidence, dict(real, completed=True), 0, 'platform-finished'))          # a failed step is enough
            (evidence / 'dump-main.out.txt').write_text(
                'Authentication error!\nСоединение с хранилищем конфигурации не установлено\n', encoding='utf-8')
            reason = safe_apply.verification_failure(evidence, real, 1, 'platform-finished')
            self.assertIn('ошибка подключения', reason)
            self.assertIn('Authentication error!', reason)
            for line in ('Ошибка аутентификации пользователя\n', 'AUTHENTICATION ERROR!\n', 'authentication Error!\n',
                         'СОЕДИНЕНИЕ С ХРАНИЛИЩЕМ КОНФИГУРАЦИИ НЕ УСТАНОВЛЕНО\n'):
                (evidence / 'dump-main.out.txt').write_text(line, encoding='utf-8')
                self.assertIn('ошибка подключения', safe_apply.verification_failure(evidence, ok, 0, 'platform-finished'),
                              line)       # case-insensitive, even with completed=true


if __name__ == '__main__':
    unittest.main(verbosity=2)
