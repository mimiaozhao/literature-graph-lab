// The address must identify the task actually shown, including the empty form.
export function expansionRoute(href,id){
  const url=new URL(href);
  if(url.searchParams.get('view')!=='expansion')return null;
  if(id)url.searchParams.set('expansion',id);else url.searchParams.delete('expansion');
  return url.href;
}
export function syncExpansionRoute(id){
  if(!globalThis.location||!globalThis.history?.replaceState)return;
  const url=expansionRoute(location.href,id);
  if(url&&url!==location.href)history.replaceState(history.state,'',url);
}
