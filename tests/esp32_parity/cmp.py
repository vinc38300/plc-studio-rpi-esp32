import json
a=json.load(open('cpyenv/result_cpy.json')); b=json.load(open('mpenv/result_mp.json'))
tot=0; bad=0
for sc in a:
    for part in ('regs','gpio','mem'):
        for k in sorted(set(a[sc][part])|set(b[sc][part])):
            va=a[sc][part].get(k); vb=b[sc][part].get(k); tot+=1
            if va!=vb and not (isinstance(va,(int,float)) and isinstance(vb,(int,float)) and abs(va-vb)<=0.002):
                bad+=1
                if bad<=20: print('DIFF',sc,part,k,va,vb)
print('comparés',tot,'différences',bad)
for sc in a: print(sc,'K4',a[sc]['gpio'].get('13'),b[sc]['gpio'].get('13'),'| cause',a[sc]['regs'].get('RF375'),b[sc]['regs'].get('RF375'))
