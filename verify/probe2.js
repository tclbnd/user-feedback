var names = ['read','load','print','readFile','readdir','readdirSync','listDir','system','quit','gc','run','write','writeFile','os','fs','process','globalThis','Function','eval'];
for (var i = 0; i < names.length; i++) {
  try { print(names[i], '=>', typeof globalThis[names[i]]); } catch (e) { print(names[i], 'ERR', e); }
}
print('global keys sample:', Object.getOwnPropertyNames(globalThis).filter(function(k){ return /read|dir|file|fs|load|system|exec/i.test(k); }).join(','));
