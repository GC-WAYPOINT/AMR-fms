const {test}=require('node:test');
const assert=require('node:assert/strict');
const edit=require('../static/roadmap-editor.js');
test('이동·삭제 시 연결 길이와 참조를 보존한다',()=>{
 const g={nodes:[{node_id:'a',x:0,y:0},{node_id:'b',x:3,y:0},{node_id:'c',x:6,y:0}],edges:[{from_node:'a',to_node:'b',length:3},{from_node:'b',to_node:'c',length:3}],locations:{goal:'c'}};
 assert.equal(edit.components(g).length,1);
 edit.move(g,'b',3,4);assert.equal(g.edges[0].length,5);assert.equal(g.nodes[1].source,'MANUAL');
 assert.throws(()=>edit.move(g,'c',7,0));assert.throws(()=>edit.remove(g,'c'));
 edit.remove(g,'b');assert.equal(g.edges.length,0);assert.equal(edit.components(g).length,2);
});
