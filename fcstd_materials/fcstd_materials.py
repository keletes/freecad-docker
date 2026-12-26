"""
Workaround for a FreeCAD bug (1.1.4 and 26.3): on opening a file whose ShapeMaterial UUID is in no installed
library it logs "Invalid Document.xml: Material not found", and every object saved after that one loads empty
(properties, shape, embedded material copies). So such a file is opened from a temporary copy where the unknown
UUIDs are rewritten to FreeCAD's "Default" material, the one it falls back to anyway. A program that then saves
the document puts the original UUIDs back with `restore`.

Self-contained (standard library and FreeCAD's Materials), for any process that opens a user's FCStd. The XML is
untrusted: it is parsed as a stream and never held whole.
"""

import os
import re
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from xml.parsers import expat
from xml.sax.saxutils import escape

DEFAULT_MATERIAL = '7f9fd73b-50c9-41d8-b7b2-575a030c1eeb'
DEFAULT_TAG = f'<PropertyMaterial uuid="{DEFAULT_MATERIAL}"'.encode()
CHUNK = 1024 * 1024


def _materials(path, found):
  """Call `found(object name, property name, uuid, byte offset of the tag)` for each material of Document.xml"""
  name = prop = None

  def start(tag, attributes):
    nonlocal name, prop
    if tag == 'Object':
      name = attributes.get('name')
    elif tag == 'Property':
      prop = attributes.get('name')
    elif tag == 'PropertyMaterial' and attributes.get('uuid'):
      found(name, prop, attributes['uuid'], parser.CurrentByteIndex)

  # handlers, no tree: the memory does not grow with the elements (a tiny zip can expand to millions)
  parser = expat.ParserCreate()
  parser.StartElementHandler = start
  with zipfile.ZipFile(path) as archive, archive.open('Document.xml') as xml:
    parser.ParseFile(xml)


def _scan(path):
  """(every material UUID in Document.xml, object name -> the UUID of its ShapeMaterial)"""
  uuids, shapes = set(), {}

  def found(name, prop, uuid, offset):
    uuids.add(uuid)
    if prop == 'ShapeMaterial':
      shapes[name] = uuid

  _materials(path, found)
  return uuids, shapes


def _entry_name(info):
  """
  The entry's name as written. FreeCAD writes UTF-8 names without the flag saying so (0x800), which zipfile then
  reads as cp437: writing that back would rename the file, and the object that includes it would lose it.
  """
  if info.flag_bits & 0x800:
    return info.filename
  try:
    return info.filename.encode('cp437').decode('utf-8')
  except UnicodeError:
    return info.filename


def _copy(source, target, document):
  """Copy the zip `source` to `target`, Document.xml going through `document(reader, writer)`"""
  with zipfile.ZipFile(source) as archive, zipfile.ZipFile(target, 'w') as copy:
    for info in archive.infolist():   # same order: FreeCAD reads the entries as they come
      entry = zipfile.ZipInfo(_entry_name(info), info.date_time)
      entry.compress_type = zipfile.ZIP_DEFLATED
      entry.file_size = info.file_size
      with archive.open(info) as reader, copy.open(entry, 'w') as writer:
        if info.filename == 'Document.xml':
          document(reader, writer)
        else:
          shutil.copyfileobj(reader, writer, CHUNK)


def _rewrite(source, target, uuids):
  """Copy the zip `source` to `target`, `uuids` replaced by the Default material in Document.xml"""
  needles = [f'<PropertyMaterial uuid="{uuid}"'.encode() for uuid in uuids]
  pattern = re.compile(b'|'.join(map(re.escape, needles)))
  keep = max(map(len, needles)) - 1   # a match may straddle two chunks

  def document(reader, writer):
    pending = b''
    while chunk := reader.read(CHUNK):
      pending = pattern.sub(DEFAULT_TAG, pending + chunk)
      writer.write(pending[:-keep])
      pending = pending[-keep:]
    writer.write(pending)

  _copy(source, target, document)


def _prepare(path, directory, log):
  """(the file to open, object name -> unknown ShapeMaterial UUID), the copy going into `directory`"""
  import Materials
  uuids, shapes = _scan(path)
  manager = Materials.MaterialManager()
  unknown = set()
  for uuid in uuids:
    try:
      manager.getMaterial(uuid)
    except LookupError:
      unknown.add(uuid)
  if not unknown:
    return path, {}
  log(f'materials in no library here, opened as Default: {", ".join(sorted(unknown))}')
  copy = os.path.join(directory(), os.path.basename(path))
  _rewrite(path, copy, unknown)
  return copy, {name: uuid for name, uuid in shapes.items() if uuid in unknown}


@contextmanager
def openable(path, log):
  """
  Yields (the file FreeCAD should open, object name -> its ShapeMaterial UUID that no library here has). A file
  with no unknown material is yielded as is; otherwise a copy with the same name, removed on the way out.
  This is only a workaround: when it cannot be applied, the file is yielded as is (logged).
  """
  made = []

  def directory():
    made.append(tempfile.mkdtemp(dir=os.path.dirname(os.path.abspath(path))))
    return made[0]

  try:
    try:
      prepared = _prepare(path, directory, log)
    except Exception as error:
      log(f'cannot look for unknown materials, opening the file as it is: {error!r}')
      prepared = path, {}
    yield prepared
  finally:
    for item in made:
      shutil.rmtree(item, ignore_errors=True)


def restore(path, lost):
  """
  Put the UUIDs `openable` replaced back into the FCStd saved at `path`: `lost` is the map it yielded. Only an
  object of the map whose ShapeMaterial is still Default is changed. The file is replaced atomically, and left
  untouched when there is nothing to put back. Raises when the file cannot be read or written.
  """
  if not lost:
    return
  tags = {}   # object name -> (offset of its tag, the tag to write): at most one per object of the map

  def found(name, prop, uuid, offset):
    if prop == 'ShapeMaterial' and uuid == DEFAULT_MATERIAL and name in lost:
      value = escape(lost[name], {'"': '&quot;', '\t': '&#9;', '\n': '&#10;', '\r': '&#13;'})
      tags[name] = offset, f'<PropertyMaterial uuid="{value}"'.encode()

  _materials(path, found)
  if not tags:
    return

  def document(reader, writer):
    position = 0
    for offset, tag in sorted(tags.values()):
      while position < offset:
        chunk = reader.read(min(CHUNK, offset - position))
        writer.write(chunk)
        position += len(chunk)
      head = reader.read(len(DEFAULT_TAG))
      writer.write(tag if head == DEFAULT_TAG else head)
      position += len(head)
    shutil.copyfileobj(reader, writer, CHUNK)

  target = os.path.realpath(path)
  with tempfile.TemporaryDirectory(dir=os.path.dirname(target)) as directory:
    copy = os.path.join(directory, os.path.basename(target))
    _copy(target, copy, document)
    shutil.copymode(target, copy)
    os.replace(copy, target)
