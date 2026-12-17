export function queueSummary(q={}) {
  const tasks=q.active_tasks??(q.active?[q.active]:[]);
  const occupied=(q.processing?.workers||[]).filter(w=>w.task_id).length;
  const parts=[];
  if(occupied)parts.push(`文献处理 ${occupied}/${q.processing.capacity} 篇并行`);
  if(tasks.length)parts.push(tasks.map(t=>`${t.label}执行中`).join(' · '));
  const labels={zotero_read:'Zotero 选文',zotero_import:'Zotero 导入',expand:'图谱扩展',download:'下载'};
  const jobs=new Map();
  for(const job of q.jobs||[]){
    const label=labels[job.kind]||'后台任务';
    jobs.set(label,(jobs.get(label)||0)+1);
  }
  for(const [label,amount] of jobs)parts.push(label+' '+amount+' 项');
  const waiting=q.waiting?.length||0;
  if(waiting)parts.push(`另有 ${waiting} 项排队`);
  return parts.join(' · ')||'后台空闲';
}
