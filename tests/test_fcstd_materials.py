"""Unknown materials: stdlib only, a fake `Materials`, crafted archives. Run: python3 -m unittest discover -s tests"""

import os, sys, tempfile, tracemalloc, types, unittest, zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "fcstd_materials"))
import fcstd_materials
from fcstd_materials import DEFAULT_MATERIAL as DEFAULT, openable, restore

STEEL = "4b849c55-6b3a-4f75-a055-40c0d0324596"
UNKNOWN = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


class Manager:
  def getMaterial(self, uuid):
    if uuid not in (DEFAULT, STEEL):
      raise LookupError(uuid)


class FreeCADEntry(zipfile.ZipInfo):
  """A zip entry as FreeCAD writes it: a UTF-8 name without the 0x800 flag"""
  def _encodeFilenameFlags(self):
    return self.filename.encode(), self.flag_bits & ~0x800


def document(materials, prop="ShapeMaterial"):
  """Document.xml with one object per (name, uuid)"""
  objects = "".join(
    f'<Object name="{name}"><Properties><Property name="{prop}" type="Materials::PropertyMaterial">\n'
    f'<PropertyMaterial uuid="{uuid}"/>\n</Property></Properties></Object>\n' for name, uuid in materials.items())
  return f'<?xml version="1.0" encoding="utf-8"?>\n<Document><ObjectData>\n{objects}</ObjectData></Document>\n'.encode()


class MaterialsTest(unittest.TestCase):
  def setUp(self):
    self.dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.dir.cleanup)
    fake = types.SimpleNamespace(MaterialManager=Manager)
    patcher = mock.patch.dict(sys.modules, {"Materials": fake})
    patcher.start()
    self.addCleanup(patcher.stop)

  def path(self, name):
    return os.path.join(self.dir.name, name)

  def fcstd(self, xml, name="cad.FCStd", extra=()):
    with zipfile.ZipFile(self.path(name), "w") as archive:
      archive.writestr(FreeCADEntry("Document.xml"), xml)
      for entry, content in extra:
        archive.writestr(FreeCADEntry(entry), content)
    return self.path(name)

  def read(self, path, entry="Document.xml"):
    with zipfile.ZipFile(path) as archive:
      return archive.read(entry)

  def bytes_of(self, path):
    with open(path, "rb") as file:
      return file.read()

  def test_files_with_known_materials_are_opened_as_they_are(self):
    path = self.fcstd(document({"A": STEEL}))
    with openable(path, lambda message: None) as result:
      self.assertEqual(result, (path, {}))

  def test_unknown_materials_across_chunks_are_rewritten(self):
    xml = document({"A": UNKNOWN, "B": STEEL, "C": OTHER})
    path = self.fcstd(xml)
    with mock.patch.object(fcstd_materials, "CHUNK", 7):
      with openable(path, lambda message: None) as (source, lost):
        self.assertNotEqual(source, path)
        self.assertEqual(os.path.basename(source), "cad.FCStd")
        rewritten = self.read(source)
    self.assertEqual(rewritten, document({"A": DEFAULT, "B": STEEL, "C": DEFAULT}))
    self.assertEqual(lost, {"A": UNKNOWN, "C": OTHER})
    self.assertFalse(os.path.exists(source))
    self.assertEqual(self.read(path), xml)

  def test_other_material_properties_are_rewritten_but_not_listed(self):
    path = self.fcstd(document({"A": UNKNOWN}, prop="Other"))
    with openable(path, lambda message: None) as (source, lost):
      self.assertNotIn(UNKNOWN.encode(), self.read(source))
      self.assertEqual(lost, {})

  def test_a_file_that_cannot_be_prepared_is_opened_as_it_is(self):
    def opened(path):
      messages = []
      with openable(path, messages.append) as result:
        self.assertEqual(result, (path, {}))
      self.assertIn("as it is", messages[-1])

    opened(self.fcstd(b"<Document><a", "malformed.FCStd"))
    with zipfile.ZipFile(self.path("empty.FCStd"), "w") as archive:
      archive.writestr("other", b"")
    opened(self.path("empty.FCStd"))
    full = self.fcstd(document({"A": UNKNOWN}), "full.FCStd")
    with mock.patch.object(fcstd_materials, "_rewrite", side_effect=OSError(28, "No space left on device")):
      opened(full)
    self.assertEqual([name for name in os.listdir(self.dir.name) if os.path.isdir(self.path(name))], [])
    # what goes wrong while the file is being opened is the caller's
    with self.assertRaisesRegex(RuntimeError, "open failed"):
      with openable(full, lambda message: None):
        raise RuntimeError("open failed")

  def test_scanning_many_elements_keeps_no_tree(self):
    with zipfile.ZipFile(self.path("big.FCStd"), "w", zipfile.ZIP_DEFLATED) as archive:
      archive.writestr("Document.xml", b"<Document>" + b"<a/>" * 2_000_000 + b"</Document>")
    tracemalloc.start()
    try:
      fcstd_materials._scan(self.path("big.FCStd"))
      restore(self.path("big.FCStd"), {"A": UNKNOWN})
      peak = tracemalloc.get_traced_memory()[1]
    finally:
      tracemalloc.stop()
    self.assertLess(peak, 20 * 1024 * 1024)

  def test_restore_puts_back_only_what_is_still_default(self):
    # kept Default, given another material, not in the map, deleted (C)
    path = self.fcstd(document({"A": DEFAULT, "B": STEEL, "New": DEFAULT, "D": DEFAULT}))
    with mock.patch.object(fcstd_materials, "CHUNK", 7):
      restore(path, {"A": UNKNOWN, "B": UNKNOWN, "C": UNKNOWN, "D": OTHER})
    self.assertEqual(self.read(path), document({"A": UNKNOWN, "B": STEEL, "New": DEFAULT, "D": OTHER}))

  def test_restore_leaves_other_material_properties(self):
    path = self.fcstd(document({"A": DEFAULT}, prop="Other"))
    before = self.bytes_of(path)
    restore(path, {"A": UNKNOWN})
    self.assertEqual(self.bytes_of(path), before)

  def test_openable_then_restore_round_trips(self):
    xml = document({"Pi\u00e8ce": UNKNOWN, "B": STEEL})
    path = self.fcstd(xml)
    with openable(path, lambda message: None) as (source, lost):
      saved = self.fcstd(self.read(source), "saved.FCStd")
    restore(saved, lost)
    self.assertEqual(self.read(saved), xml)

  def test_restore_keeps_the_other_entries_and_the_mode(self):
    entries = [("z.bin", os.urandom(4096)), ("bois-ch\u00eane.png", b"png"), ("GuiDocument.xml", b"<Document/>")]
    path = self.fcstd(document({"A": DEFAULT}), extra=entries)
    os.chmod(path, 0o640)
    restore(path, {"A": UNKNOWN})
    with zipfile.ZipFile(path) as archive:
      self.assertEqual(archive.namelist(), ["Document.xml"] + [name for name, content in entries])
    for name, content in entries:
      self.assertEqual(self.read(path, name), content)
    self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
    self.assertEqual(os.listdir(self.dir.name), ["cad.FCStd"])

  def test_restore_escapes_the_uuid(self):
    hostile = 'x"/><Object name="y">&\n'
    path = self.fcstd(document({"A": DEFAULT}))
    restore(path, {"A": hostile})
    self.assertEqual(fcstd_materials._scan(path), ({hostile}, {"A": hostile}))

  def test_restore_with_an_empty_map_is_a_no_op(self):
    restore(self.path("missing.FCStd"), {})

  def test_a_failed_restore_leaves_the_file_as_it_was(self):
    path = self.fcstd(document({"A": DEFAULT}))
    before = self.bytes_of(path)
    with mock.patch.object(fcstd_materials.os, "replace", side_effect=OSError(28, "No space left on device")):
      with self.assertRaises(OSError):
        restore(path, {"A": UNKNOWN})
    self.assertEqual(self.bytes_of(path), before)
    self.assertEqual(os.listdir(self.dir.name), ["cad.FCStd"])


if __name__ == "__main__":
  unittest.main()
