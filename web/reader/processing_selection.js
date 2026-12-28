// Selection uses the reader's existing catalog, canonical identities and
// eligibility preview. It never creates model work until the user submits.
export const PROCESS_GROUP_SIZE=20;
export const groups=(values,size)=>Array.from({length:Math.ceil(values.length/size)},(_,i)=>values.slice(i*size,(i+1)*size));

export async function pendingPapers(read,progress=()=>{}){
  const found=new Map();
  for(const status of ['unprocessed','attention']){
    let offset=0;
    while(true){
      const page=await read('/papers?'+new URLSearchParams({fulltext:'available',status,offset:String(offset),limit:'200'}));
      if(!Array.isArray(page.papers)||!Number.isFinite(page.total))throw Error('文献库返回不完整，已保留原选择，请刷新后重试。');
      if(!page.papers.length&&offset<page.total)throw Error('文献库正在变化，本次未能读完所有页，请重试。');
      for(const p of page.papers){
        const id=p.id||p.paper_id;
        if(id&&p.processable===true&&!p.processing_active&&['unprocessed','attention'].includes(p.reading_status))found.set(id,p);
      }
      offset+=page.papers.length;progress(`正在跨页读取待处理文献，已找到 ${found.size} 篇…`);
      if(offset>=page.total||!page.papers.length)break;
    }
  }
  return [...found.values()];
}

export async function previewPapers(read,ids,reprocess=false){
  const rows=new Map();
  for(const chunk of groups([...new Set(ids)],200)){
    const preview=await read('/processing/preview',{method:'POST',body:{paper_ids:chunk,reprocess}});
    if(!Array.isArray(preview.papers))throw Error('未能确认文献是否可处理，已保留原选择。');
    for(const row of preview.papers)rows.set(row.paper_id,row);
  }
  return [...rows.values()];
}

export async function latestAdded(read){
  const response=await read('/expansions');
  const latest=(response.sessions||[]).filter(s=>s.counts?.success>0)
    .sort((a,b)=>(b.created_at||'').localeCompare(a.created_at||''))[0];
  if(!latest)throw Error('暂无新增成功的扩充批次。本地 PDF 导入后会自动选中可处理项，也可使用“全选有 PDF 待处理”。');
  const detail=await read('/expansions/'+encodeURIComponent(latest.id)+'?limit=1');
  if(!Array.isArray(detail.results))throw Error('未能读取最新入库清单，请重试。');
  return {id:detail.id,ids:[...new Set(detail.results.filter(r=>r.status==='success').map(r=>r.paper_id))],
    title:detail.prompt||latest.prompt||'最新扩充任务',created_at:detail.created_at||latest.created_at};
}

export async function retryOwners(read,ids){
  const remaining=new Set(ids),owners=new Map();let offset=0;
  while(remaining.size){
    const page=await read('/batches?summary=true&limit=200&offset='+offset);
    if(!Array.isArray(page.batches))throw Error('未能核对原处理任务，请刷新后重试。');
    for(const batch of page.batches){
      if(!(batch.kind==='process'||batch.process))continue;
      for(const item of batch.items||[])if(remaining.has(item.paper_id)){
        if(item.status==='failed'&&batch.status!=='cancelled'&&!batch.session_id&&!batch.research_session_id){
          owners.set(item.paper_id,batch.id);
        }
        if(batch.status!=='cancelled')remaining.delete(item.paper_id);
      }
    }
    if(page.next_offset==null)break;
    if(page.next_offset<=offset)throw Error('处理任务分页未前进，请重试。');
    offset=page.next_offset;
  }
  return owners;
}

export async function bulkSelection(read, mode, current, progress){
  let source=current, rows;
  if(mode==='zotero'){
    if(!current?.sourceID)throw Error('请先连接要选取的 Zotero 文献库。');
    const params=new URLSearchParams({scope:mode,source_id:current.sourceID});
    const data=await read('/processing/selection?'+params);
    if(!Array.isArray(data.papers)||!Array.isArray(data.source?.ids))throw Error('未能读取 Zotero 文献清单，请重新检查连接。');
    source=data.source;
    rows=data.papers;
  }else if(!current){
    try{
      const data=await read('/processing/selection?scope='+mode);
      if(!Array.isArray(data.papers))throw Error('选文清单不完整，请刷新后重试。');
      rows=data.papers;source=data.source;
    }catch(error){
      // An already running server may still be finishing work with the previous API.
      if(error.status!==404)throw error;
      if(mode==='all')return {papers:await pendingPapers(read,progress)};
      source=await latestAdded(read);
    }
  }
  rows=rows??await previewPapers(read,source.ids);
  const papers=rows.filter(row=>row.state==='eligible').map(row=>({
    id:row.paper_id,title:row.title,processable:true,processing_active:false,reading_status:row.reading_status,
    year:row.year,doi:row.doi,processing_error:row.processing_error,
    ...(row.pdf_url?{download:{status:'downloaded',pdf_url:row.pdf_url}}:{})
  }));
  return {source,papers};
}
