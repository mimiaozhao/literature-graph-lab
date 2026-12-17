"""Reproduce visually checked OCR labels on sparse pages of the original PDF."""
import hashlib
import json
from pathlib import Path

import fitz


def recognize(page, tessdata):
    textpage = page.get_textpage_ocr(language='eng', dpi=300, full=True, tessdata=str(tessdata))
    return [{'text':w[4], 'bbox':[round(x, 2) for x in w[:4]]}
            for w in page.get_text('words', textpage=textpage)]


def verified_labels(root, source):
    root = Path(root).resolve()
    file = root/'ocr_page_context.json'
    if not file.is_file():
        return {}
    if not file.resolve().is_relative_to(root):
        raise ValueError('OCR_CONTEXT_PATH_INVALID')
    record = json.loads(file.read_text(encoding='utf-8'))
    tessdata = root.parent.parent/'.state/ocr/tessdata'
    model_hash = hashlib.sha256((tessdata/'eng.traineddata').read_bytes()).hexdigest()
    if record.get('pdf_sha256') != source['paper']['sha256'] or record.get('traineddata_sha256') != model_hash:
        raise ValueError('OCR_SOURCE_CHANGED: 原始 PDF 或 OCR 字库已变更')
    images = {p['pdf_page']:p['image_sha256'] for p in source['pages']}
    pending = set(source.get('coverage',{}).get('unresolved_pages', []))
    result = {}
    with fitz.open(root/'source/original.pdf') as doc:
        for row in record['pages']:
            n = row['page']
            if type(n) is not int or n in result or n not in pending or row['image_sha256'] != images[n]:
                raise ValueError('OCR_PAGE_MISMATCH')
            checked = row['labels']
            recognized = recognize(doc[n-1], tessdata)
            if (not checked or any(w not in recognized for w in checked) or
                    len({(w['text'],tuple(w['bbox'])) for w in checked}) != len(checked) or
                    sum(len(w['text'].strip()) for w in checked) < 20):
                raise ValueError('OCR_LABEL_MISMATCH: 原图无法复现已核对的图中标签及位置')
            result[n] = {'page':n, 'image_sha256':images[n], 'labels':checked}
    return result
