import test from 'node:test';
import assert from 'node:assert/strict';
import { topology,layout } from '../src/insights/topology.ts';

test('同一 HTTP 边的分支按路由归并，保留实际入口和路径供点击追溯', ()=>{
  const nodes = {
    entry:{id:"entry",service:"web"},
    rpc:{id:"rpc",service:"web",targets:[{id:"order",route:"GET /orders/{id}"}]},
    order:{id:"order",service:"order"},
    end:{id:"end",service:"order"},
    stock:{id:"stock",service:"stock"},
    unused:{id:"unused",service:"stock",targets:[{id:"entry",route:"GET /unused"}]}
  };
  const api = {id:"api",service:"web",paths:[
    {id:"one",nodes:["entry","rpc","order","end"]},
    {id:"two",nodes:["entry","rpc","order","stock"]}
  ]};
  const {edges,entries} = topology({nodes,apis:[api]},"web");
  assert.deepEqual(edges.map(e=>[e.from,e.to]),[["web","order"],["order","stock"]]);
  assert.equal(edges[0].routes.size,1);
  assert.equal(edges[0].calls.length,2);
  assert.equal(edges[1].calls[0].path.id,"two");
  assert.equal(edges[1].calls[0].api.id,"api");
  assert.equal(entries.get("web").length,1);
});

test('多跳依赖有方向、环可布局，缺少调用的节点仍能点击', ()=>{
  const edge=(from,to)=>({from,to,routes:new Set(),calls:[]});
  const list=["payment","order","catalog","idle"];
  const deps=[edge("catalog","order"),edge("order","payment")];
  const {boxes}=layout(list,deps);
  const x=name=>boxes.find(b=>b.name===name).x;
  assert.ok(x("catalog")<x("order") && x("order")<x("payment"));
  const cycle=layout(list,[...deps,edge("payment","catalog")]);
  assert.equal(new Set(cycle.boxes.map(b=>b.name)).size,list.length);
  assert.equal(new Set(cycle.boxes.map(b=>[b.x,b.y].join(","))).size,list.length);
  const isolated=layout(["single"],[]);
  assert.equal(isolated.boxes[0].name,"single");
});
