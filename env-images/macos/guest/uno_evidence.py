"""LibreOffice macro for setup focus and lossless in-memory snapshots of open buffers."""
import hashlib
import json
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET


def canonical(data):
    root = ET.fromstring(data)
    ns = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
    if root.find(ns + "body") is None:
        raise ValueError("incomplete flat ODF")
    for child in list(root):
        if child.tag in (ns + "meta", ns + "settings"):
            root.remove(child)
    xml = ET.canonicalize(ET.tostring(root, encoding="unicode"))
    return dict(format="odf-flat-v1", canonical_xml=xml, sha256=hashlib.sha256(xml.encode()).hexdigest())


def export(document, component):
    import unohelper
    from com.sun.star.io import XOutputStream
    from com.sun.star.beans import PropertyValue

    class Stream(unohelper.Base, XOutputStream):
        def __init__(self):
            self.data = bytearray()

        def writeBytes(self, data):
            self.data.extend(bytes(getattr(data, "value", data)))

        def flush(self):
            pass

        def closeOutput(self):
            pass

    stream = Stream()
    options = []
    for key, value in (("FilterName", "OpenDocument " + component + " Flat XML"),
                       ("OutputStream", stream), ("Overwrite", True)):
        option = PropertyValue()
        option.Name, option.Value = key, value
        options.append(option)
    document.storeToURL("private:stream", tuple(options))
    return canonical(bytes(stream.data))


def documents(desktop):
    items = desktop.getComponents().createEnumeration()
    while items.hasMoreElements():
        item = items.nextElement()
        if hasattr(item, "getURL"):
            yield item


def selected_path(doc):
    url = urlsplit(doc.getURL())
    if url.scheme == "file" and url.netloc in ("", "localhost") and not url.query and not url.fragment:
        return unquote(url.path)


def focus(desktop, path):
    matches = [doc for doc in documents(desktop) if selected_path(doc) == path]
    if len(matches) != 1:
        return False
    frame = matches[0].getCurrentController().getFrame()
    frame.activate()
    frame.getContainerWindow().toFront()
    current = desktop.getCurrentComponent()
    return current is not None and hasattr(current, "getURL") and selected_path(current) == path


def snapshots(desktop):
    rows = []
    for doc in list(documents(desktop)):
        if doc.supportsService("com.sun.star.text.TextDocument"):
            component = "Text"
        elif doc.supportsService("com.sun.star.sheet.SpreadsheetDocument"):
            component = "Spreadsheet"
        else:
            continue
        rows.append(dict(url=doc.getURL(), runtime_uid=str(doc.getPropertyValue("RuntimeUID") or ""),
                         full_document=export(doc, component)))
    return rows


def run(*args):
    try:
        desktop = XSCRIPTCONTEXT.getDesktop()
        result = dict(focused=focus(desktop, DOCUMENT)) if DOCUMENT else dict(documents=snapshots(desktop))
    except Exception as exc:
        result = {"error": type(exc).__name__}
    with open(OUT_PATH, "w", encoding="utf-8") as output:
        json.dump(result, output)


g_exportedScripts = (run,)
