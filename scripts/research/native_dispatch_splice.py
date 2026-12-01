"""Fixed-image 895 group-23 jump splice; experimental, not a compiler pass.

This requires the exact archived SSA/kernel pair checked by analyze().  The
scratch proof uses the unmodified schedule as a conservative lifetime envelope,
including full vector vselect footprints. The memory lifetime check assumes
the two standard disjoint index/value layouts and single-core execution.
"""
import json
from scripts.research.native_dispatch_bound import analyze
from scripts.research.native_dispatch_pair import materialize_from_bits


def splice(fixture):
    p=str(fixture) + '/'
    x=json.load(open(p+'graded.ssa.json')); k=json.load(open(p+'graded.kernel.json')); c=next(z for z in analyze(p+'graded.ssa.json',p+'graded.kernel.json')['candidates'] if z['group']==23)
    ssa={o['id']:o for o in x['ssa_ops']}; defs={int(o['dest'][1:].split('_')[0]):o for o in x['ssa_ops'] if o.get('dest')}; physical={o['id']:o for o in x['ops']}; bits=c['bit_vregs']; addrs=[x['vreg_to_addr'][f'VReg {{ id: {v}, width: Vector }}'] for v in bits]; cut=max(ssa[i]['cycle'] for i in c['old_load_ops'])+1; capture=defs[bits[1]]['cycle']+1
    assert (cut,capture)==(831,785)
    # The table moves from original group loads at 827..830 to the cut.
    # Prove the intervening stores use values_p + 48/72, conditional on
    # the two official layouts' values_p == indices_p + 256 contract.
    first_load=min(ssa[i]['cycle'] for i in c['old_load_ops'])
    stores=[o for o in x['ops'] if o['engine']=='store' and first_load<=o['cycle']<cut]
    assert [(o['cycle'],o['id'],o['opcode']) for o in stores]==[(829,13417,'vstore'),(830,13420,'vstore')]
    offsets=[]
    for store in stores:
     source=ssa[store['id']]['srcs'][0]['VReg']['id']; add=defs[source]
     assert add['opcode']=='+' and len(add['srcs'])==2
     left,right=[s['VReg']['id'] for s in add['srcs']]; pointer=defs[left]; constant=defs[right]
     assert pointer['opcode']=='load' and constant['opcode']=='const_choice'
     header_id=pointer['srcs'][0]['VReg']['id']; header=defs[header_id]
     assert header['opcode'] in ('const','const_choice') and header['srcs']==[{'Imm':6}]
     offsets.append(constant['srcs'][0]['Imm'])
    assert offsets==[48,72] and all(256+off>=248 for off in offsets)
    events=[[] for _ in range(1536)]
    for o in x['ops']:
     reads=set(o['reads']); writes=set(o['writes'])
     if o['engine']=='flow' and o['opcode']=='vselect':
      dest,cond,left,right=map(int,o['slot'][1:]); writes.update(range(dest,dest+8))
      for base in (cond,left,right):reads.update(range(base,base+8))
     for a in reads|writes:events[a].append((o['cycle'],a in reads,a in writes))
    for es in events:es.sort()
    def available(start,end):
     result=[]
     for a,es in enumerate(events):
      if any(start<=t<end for t,_,_ in es):continue
      future=[(t,r,w) for t,r,w in es if t>=end]
      if future and any(r for t,r,w in future if t==future[0][0]):continue
      result.append(a)
     return set(result)
    # The two unsaved vectors must remain bit-identical until the cut.
    for v,addr in ((bits[0],addrs[0]),(bits[2],addrs[2])):
     born=defs[v]['cycle']
     assert all(not any(born<t<cut and w for t,r,w in events[a]) for a in range(addr,addr+8))
    keep=available(capture,cut); temp=set(available(cut,cut))
    def takeblock(pool,n=8):
     for i in range(0,1536):
      if set(range(i,i+n))<=pool:
       pool.difference_update(range(i,i+n));return i
     raise RuntimeError('no contiguous scratch block')
    saved=takeblock(keep); capture_zero=takeblock(keep,1); temp.discard(capture_zero)
    # reserve preserved input, all output words, and the saved vector regardless of free analysis
    out=[x['vreg_to_addr'][f'VReg {{ id: {v}, width: Scalar }}'] for row in c['field_vregs'] for v in row]
    for a in out+list(range(saved,saved+8))+[v+i for v in (addrs[0],addrs[2]) for i in range(8)]:temp.discard(a)
    m={}
    def bind(v,n):
     a=takeblock(temp,n)
     for i in range(n):m[v+i]=a+i
    bind(0,1);bind(1,8);bind(9,2);bind(32,24);bind(96,20);bind(160,16)
    for i,a in enumerate(out):m[64+i]=a
    for i,a in enumerate((addrs[0],saved,addrs[2])):
     for j in range(8):m[128+8*i+j]=a+j
    header,ptr,addr1,addr2=[takeblock(temp,1) for _ in range(4)]
    # Capture the middle predicate immediately after its definition.
    copy=[{'load':[('const',capture_zero,0)]},{'alu':[('+',saved+i,addrs[1]+i,capture_zero) for i in range(8)]}]
    # Load index pointer from header and then three contiguous records blocks.
    pre=[
        {'load':[('const',m[0],0)]},
        {'load':[('const',header,5),('const',ptr,224)]},
        {'load':[('load',header,header)]},
        {'alu':[('+',header,header,ptr)]},
        {'load':[('vload',m[32],header)]},
        {'load':[('const',ptr,8)]},
        {'alu':[('+',addr1,header,ptr)]},
        {'alu':[('+',addr2,addr1,ptr)],'load':[('vload',m[40],addr1)]},
        {'load':[('vload',m[48],addr2)]},
    ]
    base=cut+len(copy)+len(pre)
    def trans(slot,engine):
     op,*args=slot
     if engine=='alu':return (op,*(m[a] for a in args))
     if engine=='valu':return (op,*(m[a] for a in args))
     if engine=='load':return (op,m[args[0]],*args[1:])
     if engine=='flow' and op=='jump_indirect':return (op,m[args[0]])
     return tuple(slot)
    fragment=[{eng:[trans(slot,eng) for slot in slots] for eng,slots in b.items()} for b in materialize_from_bits(base,True)]
    remove={i for i in c['old_select_ops']+[c['address_op']]+c['old_load_ops']}
    image=[]
    for t,b0 in enumerate(k['instrs']):
     if t==capture:image.extend(copy)
     if t==cut:image.extend(pre+fragment)
     b={eng:[tuple(s) for s in slots] for eng,slots in b0.items()}
     for i in remove:
      o=physical[i]
      if o['cycle']==t:
       slot=tuple(int(v) if isinstance(v,str) and v.isdigit() else v for v in o['slot']); b[o['engine']].remove(slot)
     image.append({eng:slots for eng,slots in b.items() if slots})
    assert len(image)==1173 and len(k['instrs'])==895
    return image, {'cut':cut,'capture':capture,'saved':saved,'fields':out,'base_pc':base,'extra_dynamic_cycles':26}


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture")
    parser.add_argument("output")
    args=parser.parse_args()
    image,meta=splice(args.fixture)
    kernel=json.load(open(str(args.fixture)+"/graded.kernel.json"))
    kernel["instrs"]=image
    with open(args.output,"w") as output:json.dump(kernel,output)
    print(json.dumps(meta,sort_keys=True))
