"""DOM snapshots and file parsers for Flow's Nano Banana 3 template tools."""

from __future__ import annotations

import base64
import binascii
import struct

LAYER_STATE = r"""previous => {
  const rows = [...document.querySelectorAll('.fl-layer-row')];
  const ids = [...new Set(rows.map(row => row.dataset.id).filter(Boolean))];
  // the slicing preview stays in the DOM, hidden, after a split: only a shown one means busy
  const busy = [...document.querySelectorAll('img.fl-slicing-img')]
                 .some(img => img.getClientRects().length > 0) ||
               /\bsplitting\b|\bbeing layered\b/i.test(document.body.innerText);
  if (previous === null || busy || ids.length !== rows.length || !ids.length ||
      (ids.length === previous.length && ids.every(id => previous.includes(id)))) {
    return {ids, layers: []};
  }
  const layers = rows.map(row => {
    const img = row.querySelector('.fl-layer-thumb img');
    return {index: row.dataset.idx, name: img?.alt, src: img?.getAttribute('src')};
  });
  return {ids, layers: layers.every(layer => layer.src?.startsWith('data:image/')) ? layers : []};
}"""

# Keep the previous scene in the frame, where comparing it costs no browser round trips for
# the base64 plates (over 20 MB observed). Send the new SVG to Python only when it is ready.
SVG_STATE = r"""baseline => {
  // Cheap on purpose: the editor keeps several 20-50 MB scenes in the page, and reading
  // their outerHTML every poll took 26-93 s live and once took the remote browser down.
  // A scene is an <svg> with <image> plates; its signature is what a new scene changes.
  const key = Symbol.for('aistudio.svgEditor');
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let busy = [...document.querySelectorAll('[role=progressbar], progress, [aria-busy=true]')]
    .some(el => !el.closest('svg') && el.getClientRects().length > 0);
  for (let node = walker.nextNode(); node && !busy; node = walker.nextNode()) {
    const el = node.parentElement;
    busy = !!el && !el.closest('svg') && el.getClientRects().length > 0 &&
      /^\s*(?:restoring editable layers|generating|creating|working)(?:[\s.\u2026:]|$)/i
        .test(node.textContent);
  }
  const nodes = [...document.querySelectorAll('svg')];
  const signature = el => {
    const images = [...el.getElementsByTagName('image')].map(img => {
      const href = img.getAttribute('href') || img.getAttribute('xlink:href') || '';
      return href.length + ':' + href.slice(-48);
    });
    const texts = [...el.getElementsByTagName('text')].map(t => t.textContent);
    const count = el.getElementsByTagName('*').length;
    return count + '|' + images.join(',') + '|' + texts.join('\u241e');
  };
  const signatures = nodes.map(signature);
  if (baseline || !document[key]) document[key] = {previous: new Set(signatures)};
  document[key].nodes = nodes;
  const previous = document[key].previous;
  return {busy,
          sizes: nodes.map(el => el.getElementsByTagName('image').length
            ? el.getElementsByTagName('*').length : 0),
          changed: signatures.map(sig => !previous.has(sig))};
}"""

# A cheap look while the editor restores its last scene: outerHTML of a 48 MB scene took
# 26-93 s per call live while the page was still busy, so count elements instead.
SVG_SETTLED = r"""() => {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let busy = [...document.querySelectorAll('[role=progressbar], progress, [aria-busy=true]')]
    .some(el => !el.closest('svg') && el.getClientRects().length > 0);
  for (let node = walker.nextNode(); node && !busy; node = walker.nextNode()) {
    const el = node.parentElement;
    busy = !!el && !el.closest('svg') && el.getClientRects().length > 0 &&
      /^\s*(?:restoring editable layers|generating|creating|working)(?:[\s.\u2026:]|$)/i
        .test(node.textContent);
  }
  return {busy, shape: [...document.querySelectorAll('svg')]
    .map(el => el.getElementsByTagName('*').length).join(',')};
}"""

SERIALIZE_SVG = r"""async index => {
  const svg = document[Symbol.for('aistudio.svgEditor')].nodes[index].cloneNode(true);
  const xmlns = 'http://www.w3.org/2000/xmlns/';
  const xlink = 'http://www.w3.org/1999/xlink';
  svg.setAttributeNS(xmlns, 'xmlns', 'http://www.w3.org/2000/svg');
  if ([svg, ...svg.querySelectorAll('*')].some(el => [...el.attributes].some(attr =>
      attr.namespaceURI === xlink || attr.name.startsWith('xlink:')))) {
    svg.setAttributeNS(xmlns, 'xmlns:xlink', xlink);
  }
  // Use the same SDK capability check as the editor. A layered save produces one item,
  // while Flow.save exports the individual plates plus the composite.
  const sdk = await import('flow-sdk').catch(() => null);
  const layered = typeof sdk?.Flow?.media?.saveLayeredSvg === 'function';
  return {xml: new XMLSerializer().serializeToString(svg), layered,
          images: svg.querySelectorAll('image').length, texts: svg.querySelectorAll('text').length};
}"""

IMAGE_SUFFIX = {"image/png": "png", "image/jpeg": "jpg"}


def decode_image_url(url: str) -> tuple[str, bytes]:
    """Decode the base64 PNG and JPEG data URLs in Image Extract's layer thumbnails."""
    header, comma, payload = url.partition(",")
    mime, encoding = header.removeprefix("data:").split(";", 1) if ";" in header else ("", "")
    if not (header.startswith("data:") and comma and mime in IMAGE_SUFFIX
            and encoding == "base64" and payload):
        raise ValueError("expected a base64 PNG or JPEG data URL")
    try:
        return mime, base64.b64decode(payload, validate=True)
    except binascii.Error as exc:
        raise ValueError("invalid base64 image data") from exc


def largest_svg(sizes: list[int]) -> int | None:
    """Index of the scene SVG with the most elements; UI icons (no <image>) count as 0."""
    index = max(range(len(sizes)), key=sizes.__getitem__, default=None)
    return index if index is not None and sizes[index] > 0 else None


def image_size(data: bytes, mime: str) -> tuple[int, int]:
    """Read the dimensions of a PNG or JPEG without decoding its pixels."""
    size = None
    if mime == "image/png" and len(data) >= 24 and data.startswith(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        size = struct.unpack_from(">II", data, 16)
    elif mime == "image/jpeg" and data.startswith(b"\xff\xd8"):
        size = _jpeg_size(data)
    if size is None or 0 in size:
        raise ValueError(f"invalid {mime} header")
    return size


# JPEG start-of-frame markers that carry dimensions, including baseline and progressive.
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    pos = 2  # after Start Of Image
    while pos < len(data) and data[pos] == 0xFF:
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1  # extra marker padding is allowed
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD9, 0xDA) or pos + 2 > len(data):  # end of image or start of scan
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # markers without a length
            continue
        length = int.from_bytes(data[pos:pos + 2], "big")
        if length < 2 or pos + length > len(data):
            break
        if marker in _SOF and length >= 8:
            height, width = struct.unpack_from(">HH", data, pos + 3)
            return width, height
        pos += length
    return None
