import json,sys; d=json.load(sys.stdin); print(d.get('page'), d.get('heads'))
for f in d.get('fields',[]): print(' ', f['tag'], f['type'], '|', f['label'], '| val=', f['value'], '| opt=', f.get('opt',''), '| options=', f.get('options') or '', '| id', f['id'])
print([b['t'] for b in d.get('buttons',[])], d.get('errors'))
