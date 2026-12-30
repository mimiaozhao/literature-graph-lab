import {el, list} from './ui.js';

const kinds = {
  all:'全部类型',
  book:'专著与整书',
  chapter:'书籍章节',
  thesis:'学位论文',
  article:'期刊与会议论文',
  other:'其他资料'
};

// Only a display hint. The service validates identifiers and ISBN checksums.
export function lookupHint(value) {
  const text = value.trim().normalize('NFKC');
  const digits = text.replace(/^isbn(?:[- ]?1[03])?\s*:?\s*/i,'').replace(/[\s\-‐‑–—]/g,'');
  if (/^(?:97[89]\d{10}|\d{9}[\dx])$/i.test(digits)) return 'ISBN';
  if (/^(?:(?:doi\s*:\s*)?https?:\/\/(?:dx\.)?doi\.org\/|doi\s*:\s*)?10\.\d{4,9}\/[^\s<>"{}]+$/i.test(text)) return 'DOI';
  if (!/^https?:\/\//i.test(text)) return '';
  try {
    const url = new URL(text);
    const short = ['etheses.whiterose.ac.uk','eprints.whiterose.ac.uk','eprints.soton.ac.uk'].includes(url.hostname);
    if ((short || url.pathname.startsWith('/id/eprint/')) &&
        /^\/(?:id\/eprint\/)?[1-9]\d{0,12}(?:\/(?:\d+\/[^/]+\.pdf)?)?$/i.test(url.pathname)) return '机构库记录';
  } catch {}
  return '';
}

export function typeMenu(label, value = 'all', filter = false) {
  const select = el('select');
  select.setAttribute('aria-label', label);
  for (const [key, name] of Object.entries(kinds)) {
    if (key !== 'other' || filter) select.append(new Option(name, key));
  }
  select.value = value;
  return select;
}

export function filterCounts(select, session) {
  for (const option of select.options) {
    const count = option.value === 'all' ? session.candidate_total : session.kind_counts?.[option.value];
    option.textContent = kinds[option.value] + (count == null ? '' : '（' + count + '）');
    option.disabled = count === 0;
  }
  select.value = session.kind || 'all';
}

export function candidateAssessment(session,paper) {
  const selection = session.access_selection;
  const chosen = selection?.paper_ids;
  if (!paper.classification && selection && (
      !selection.platform_ids?.includes(paper.platform_id || 'unknown') ||
      (chosen && !Object.hasOwn(chosen,paper.paper_id)))) {
    return ['本轮未选','未纳入本轮下载范围。'];
  }
  if (!paper.classification && ['completed','partial','cancelled','round_review'].includes(session.phase)) {
    return ['未筛选','本轮已结束，保留题录供后续核对。'];
  }
  if (paper.classification==='direct' && ['doi','isbn','eprints'].includes(paper.screening_basis)) {
    return ['题录匹配',paper.reason];
  }
  if (paper.catalog_download_available) {
    return ['待核查','缺少摘要。可根据题名和书目信息选择是否尝试获取正文。'];
  }
  return null;
}

export function publicationLine(paper) {
  const who = list(paper.authors).length ? paper.authors : list(paper.editors);
  const author = who.slice(0, 3).map(a => typeof a === 'string' ? a : a?.display_name || a?.name).filter(Boolean).join('、');
  const edition = paper.edition && (/^\d+$/.test(paper.edition) ? '第 ' + paper.edition + ' 版' : paper.edition);
  return [
    kinds[paper.work_kind], paper.work_kind === 'chapter' && paper.book_title && '《' + paper.book_title + '》',
    author, paper.publisher, edition, paper.year, paper.pages && '页码 '+paper.pages,
    list(paper.isbns).length && 'ISBN ' + paper.isbns.join(' / '), paper.doi
  ].filter(Boolean).join(' · ');
}

export const publicationErrors = {
  book_preview:'来源只提供目录、预览或样章，需换用完整版本。',
  book_incomplete:'目录所列页码超出文件范围，疑似节选，待核对整书。',
  book_structure_unverified:'缺少可核对的全书目录、书签或正文，待确认完整性。',
  book_edition_mismatch:'版权页版次与目标版本不符。',
  book_isbn_mismatch:'版权页的 ISBN 与目标书号不符。',
  book_identity_unverified:'尚未从书名页和版权页核实整书 DOI 或 ISBN。',
  chapter_expected:'获取到的文件包含整书目录，需核对单章正文。',
  chapter_doi_mismatch:'未核实本章 DOI，整书 DOI 不能替代章节标识。',
  chapter_identity_unverified:'需同时确认章节题名、作者和所属书籍。'
};

export function proofSummary(row) {
  if (!row.pdf_url) return '';
  const proof = row.identity_evidence;
  if(proof?.kind==='arxiv_deposit_receipt')return 'arXiv 存档预印本 · '+proof.arxiv_id+' · 已核对下载记录和文件，未标注修订版次。';
  const arxiv=(row.source_url||'').match(/^https:\/\/arxiv\.org\/pdf\/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?$/i);
  if(arxiv&&proof?.kind!=='indexed_arxiv_preprint'){
    const version=proof?.kind==='arxiv_id_equivalence'&&proof.version?'v'+proof.version:'';
    return ['arXiv 存档 '+arxiv[1]+version,row.page_count&&row.page_count+' 页'].filter(Boolean).join(' · ');
  }
  if(proof?.kind==='indexed_arxiv_preprint'){
    return ['作者预印本 · arXiv '+proof.arxiv_id+'v'+proof.arxiv_version,
      '已核对题名、作者和出版记录，页码对应此版本',row.page_count&&row.page_count+' 页'].filter(Boolean).join(' · ');
  }
  if(proof?.kind==='hal_version_cover'){
    return ['HAL 存档版 · '+proof.deposit_id,'已核对封面 DOI 与存档编号',row.page_count&&row.page_count+' 页'].filter(Boolean).join(' · ');
  }
  if(proof?.kind==='neurips_proceedings'){
    return [proof.version_note,'已核对官方论文集编号、题名、作者和年份',row.page_count&&row.page_count+' 页'].filter(Boolean).join(' · ');
  }
  if(['ssrn_footer','aaai_proceedings','indexed_journal_receipt','osti_report','science_advances_repeated_footer','thesis_deposit_receipt','article_title_page'].includes(proof?.kind))return proof.version_note;
  const kind = {book_doi:'已核对整书 DOI', book_isbn:'已核对整书 ISBN',
    chapter_doi:'已核对章节 DOI', chapter_imprint:'已核对章节与所属书籍',
    repository_cover:'已核对来源与封面题名、作者、年份'}[proof?.kind];
  if (!kind) return '';
  const source = proof.parent_book;
  return [kind, source && '取自本机整书 PDF 第 ' + source.pdf_start + '–' + source.pdf_end + ' 页',
    proof.imprint_page && '版权信息见 PDF 第 ' + proof.imprint_page + ' 页',
    row.page_count && row.page_count + ' 页'].filter(Boolean).join(' · ');
}
