import {test} from 'node:test';
import assert from 'node:assert/strict';
import {userStats,lowUsage,deviceOption,taskGroups,matches,csv} from '../../src/features/occupancy/occupancy.ts';

const row={host_id:'host',device_id:'0',kind:'GPU',user:'alex',pid:21,start:1,last_seen:3601,duration:3600,
  shared:false,utilization_avg:75,command:'python train.py',process_started_at:1,identity_verified:true};

test('same-user processes sharing a card count once, concurrent cards count separately',()=>{
  const shared={...row,shared:true};
  const stats=userStats([shared,{...shared,pid:22,start:2},{...row,device_id:'1'},
    {...row,host_id:'host2',start:3602,last_seen:7202,utilization_avg:25}]);
  assert.deepEqual(stats,[{user:'alex',records:4,seconds:10800,peak:2,utilization:50}]);
  assert.equal(userStats([shared])[0].utilization,null);
  assert.equal(userStats([{...shared,last_seen:1,duration:0}])[0].peak,1);
  assert.notEqual(deviceOption(row),deviceOption({...row,kind:'NPU'}));
});
test('tasks only group verified same processes or related siblings, never by container alone',()=>{
  const first={...row,parent_pid:200,container:{id:'b'.repeat(64)}};
  assert.deepEqual(taskGroups([first,{...first,pid:22},{...first,pid:23,parent_pid:20},
    {...first,pid:24,identity_verified:false},{...first,pid:25,process_started_at:3}]).map(g=>g.length),[2,1,1,1]);
  assert.equal(taskGroups([row,{...row,device_id:'1'}]).length,1);
  assert.equal(taskGroups([row,{...row,pid:22}]).length,2);
});
test('search combines account, PID, path, command and container while flags require a continuous low run',()=>{
  assert.ok(matches({...row,cwd:'/src/project',container:{name:'torch'}},'Alex 21 TORCH project train.py'));
  assert.ok(!matches(row,'21 missing'));
  assert.ok(!lowUsage({...row,low_seconds:3600,longest_low_seconds:1799}));
  assert.ok(lowUsage({...row,longest_low_seconds:1800}));
});
test('CSV preserves commas, literal quotes, line breaks, ID zero and neutralizes formula cells',()=>{
  assert.equal(csv([['a,b','"quoted"',0,null],['a\nb',' =cmd','+1','@user']]),
    '\uFEFF"a,b","""quoted""","0",""\r\n"a\nb","\' =cmd","\'+1","\'@user"');
});
