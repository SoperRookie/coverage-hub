import type { Api, Scan } from "./api";

export type RoutePath = Api["paths"][number];
export interface Hop {
  from:string;
  to:string;
  caller:string;
  callee:string;
  endpoint:string;
  api:Api;
  path:RoutePath;
  index:number;
}

export function topology(scan:Scan, primary:string) {
  const dependencies = new Map<string,{from:string;to:string;routes:Set<string>;calls:Hop[]}>();
  const entries = new Map<string,Api[]>();
  for (const api of scan.apis) {
    const name = api.service || primary;
    if (!entries.has(name)) entries.set(name,[]);
    entries.get(name)!.push(api);
    for (const path of api.paths) {
      for (let i=1; i<path.nodes.length; i++) {
        const source = scan.nodes[path.nodes[i-1]];
        const target = scan.nodes[path.nodes[i]];
        if (!source.service || !target.service || source.service===target.service) continue;
        const from = source.service, to = target.service;
        const key = JSON.stringify([from,to]);
        let edge = dependencies.get(key);
        if (!edge) {
          edge = {from,to,routes:new Set(),calls:[]};
          dependencies.set(key,edge);
        }
        const endpoint = source.targets?.find(t=>t.id===target.id)?.route || target.label;
        edge.routes.add(endpoint);
        edge.calls.push({from,to,caller:source.id,callee:target.id,endpoint,api,path,index:i});
      }
    }
  }
  return {edges:[...dependencies.values()],entries};
}

// 优先把入度为零的入口排到左侧。在纯环中选择第一个服务，反向边从卡片外侧绕回。
export function layout(names:string[], edges:ReturnType<typeof topology>["edges"]) {
  const outgoing = new Map(names.map(name=>[name,new Set<string>()]));
  const degree = new Map(names.map(name=>[name,0]));
  for (const {from,to} of edges) {
    outgoing.get(from)?.add(to);
    degree.set(to,(degree.get(to)||0)+1);
  }
  const remaining = new Set(names);
  const layers:string[][] = [];
  while (remaining.size) {
    const roots = [...remaining].filter(n=>!degree.get(n));
    if (!roots.length) roots.push([...remaining].sort((a,b)=>degree.get(a)!-degree.get(b)!)[0]);
    layers.push(roots);
    for (const root of roots) {
      remaining.delete(root);
      for (const next of outgoing.get(root)!) degree.set(next,degree.get(next)!-1);
    }
  }
  const width = 174, height = 78;
  const gap = 95, row = 120, padding = 32;
  const columns = Math.max(1,Math.ceil(Math.sqrt(names.length*0.65)));
  const bands = layers.flatMap(layer => Array.from({length: Math.ceil(layer.length/columns)},
    (_,i)=>layer.slice(i*columns,i*columns+columns)));
  // 多个独立服务并排显示。连通服务按层排列，保留足够的箭头空间。
  const stacked = layers.length===1 ? bands : layers;
  const across = layers.length===1;
  const cols = across ? Math.max(...stacked.map(v=>v.length),1) : stacked.length;
  const rows = across ? stacked.length : Math.max(...stacked.map(v=>v.length),1);
  const w = cols*(width+gap)-gap+padding*2;
  const h = Math.max(188,rows*row+68);
  const boxes = stacked.flatMap((list,i)=>list.map((name,j)=>({
    name, x:padding+(across?j:i)*(width+gap), y:h/2-height/2+(across?i-(rows-1)/2:j-(list.length-1)/2)*row,
  })));
  const positions = new Map(boxes.map(b=>[b.name,b]));
  const links = edges.map((e,i)=>{
    const a=positions.get(e.from)!, b=positions.get(e.to)!;
    const x=a.x+width, y=a.y+height/2, end=b.x-5, dest=b.y+height/2;
    const length=Math.min(85,(end-x)/2);
    const bridge=a.x<b.x
      ? `M${x} ${y} C${x+length} ${y} ${end-length} ${dest} ${end} ${dest}`
      : `M${a.x+width/2} ${a.y} C${a.x+width/2} ${Math.min(a.y,b.y)-62-i%3*10} ${b.x+width/2} ${Math.min(a.y,b.y)-62-i%3*10} ${b.x+width/2} ${b.y-5}`;
    return {...e,bridge};
  });
  return {boxes,links,w,h,width,height};
}
