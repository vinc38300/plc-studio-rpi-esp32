"""Transforme une source CPython en source acceptée par MicroPython (build/déploiement).
 - f-strings -> "...".format(...)
 - annotations de type supprimées
 Aucune modification de la source d'origine."""
import ast, sys

HELPERS = (
    "import os as _os_mp\n"
    "_BASE = '/'\n"
    "def _p_expanduser(p):\n"
    "    return _BASE + p[2:] if p.startswith('~/') else p\n"
    "def _p_join(*a):\n"
    "    r = a[0]\n"
    "    for x in a[1:]:\n"
    "        r = r.rstrip('/') + '/' + x.lstrip('/')\n"
    "    return r\n"
    "def _p_exists(p):\n"
    "    try:\n"
    "        _os_mp.stat(p)\n"
    "        return True\n"
    "    except OSError:\n"
    "        return False\n"
    "def _makedirs(d, exist_ok=True):\n"
    "    cur = ''\n"
    "    for part in d.split('/'):\n"
    "        if not part:\n"
    "            cur = '/'\n"
    "            continue\n"
    "        cur = cur.rstrip('/') + '/' + part if cur else part\n"
    "        try:\n"
    "            _os_mp.mkdir(cur)\n"
    "        except OSError:\n"
    "            pass\n"
    "class _Deque:\n"
    "    def __init__(self, it=()):\n"
    "        self._l = list(it)\n"
    "        self._i = 0\n"
    "    def append(self, x):\n"
    "        self._l.append(x)\n"
    "    def popleft(self):\n"
    "        if self._i >= len(self._l):\n"
    "            raise IndexError('pop from an empty deque')\n"
    "        x = self._l[self._i]\n"
    "        self._i += 1\n"
    "        return x\n"
    "    def __len__(self):\n"
    "        return len(self._l) - self._i\n"
    "    def __bool__(self):\n"
    "        return self._i < len(self._l)\n"
    "_mp_dt_last = [None]\n"
    "def _mp_dt(eng):\n"
    "    nom = float(eng.scan_time_ms)\n"
    "    if not getattr(eng, 'adaptive_dt', False):\n"
    "        return nom\n"
    "    t = _mono()\n"
    "    last = _mp_dt_last[0]\n"
    "    _mp_dt_last[0] = t\n"
    "    if last is None:\n"
    "        return nom\n"
    "    d = (t - last) * 1000.0\n"
    "    return min(max(d, nom * 0.5), nom * 10.0)\n"
    "def _ssort(l, key=None, reverse=False):\n"
    "    kf = key if key else (lambda x: x)\n"
    "    dec = [(kf(x), i, x) for i, x in enumerate(l)]\n"
    "    dec.sort(key=lambda t: (t[0], t[1]))\n"
    "    if reverse:\n"
    "        dec.reverse()\n"
    "        out = []\n"
    "        i = 0\n"
    "        while i < len(dec):\n"
    "            j = i\n"
    "            while j < len(dec) and dec[j][0] == dec[i][0]:\n"
    "                j += 1\n"
    "            out.extend(reversed(dec[i:j]))\n"
    "            i = j\n"
    "        dec = out\n"
    "    l[:] = [t[2] for t in dec]\n"
    "def _ssorted(it, key=None, reverse=False):\n"
    "    l = list(it)\n"
    "    _ssort(l, key, reverse)\n"
    "    return l\n"
    "_cc_cache = {}\n"
    "def _cc(code, label='<exec>', mode='exec'):\n"
    "    if not isinstance(code, str):\n"
    "        return code\n"
    "    k = (label, hash(code))\n"
    "    c = _cc_cache.get(k)\n"
    "    if c is None:\n"
    "        c = compile(code, label, mode)\n"
    "        _cc_cache[k] = c\n"
    "    return c\n"
    "def _replace(a, b):\n"
    "    if _p_exists(b):\n"
    "        _os_mp.remove(b)\n"
    "    _os_mp.rename(a, b)\n\n"
    "import time as _t_mp\n"
    "_mp_last = [_t_mp.ticks_ms()]\n"
    "_mp_acc = [0]\n"
    "def _mono():\n"
    "    t = _t_mp.ticks_ms()\n"
    "    _mp_acc[0] += _t_mp.ticks_diff(t, _mp_last[0])\n"
    "    _mp_last[0] = t\n"
    "    return _mp_acc[0] / 1000.0\n\n"
    "def _dm(*ds):\n"
    "    r = {}\n"
    "    for d in ds:\n"
    "        r.update(d)\n"
    "    return r\n\n")

class T(ast.NodeTransformer):
    def visit_JoinedStr(self, node):
        fmt = []; args = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                fmt.append(str(v.value).replace('{', '{{').replace('}', '}}'))
            elif isinstance(v, ast.FormattedValue):
                spec = ''
                if v.format_spec is not None:
                    sv = v.format_spec
                    if all(isinstance(x, ast.Constant) for x in sv.values):
                        spec = ''.join(str(x.value) for x in sv.values)
                    else:
                        raise ValueError('format_spec imbriquée non gérée (ligne %d)' % node.lineno)
                conv = {115: '!s', 114: '!r', 97: '!a'}.get(v.conversion, '')
                fmt.append('{' + conv + (':' + spec if spec else '') + '}')
                args.append(self.visit(v.value))
        call = ast.Call(func=ast.Attribute(value=ast.Constant(''.join(fmt)), attr='format', ctx=ast.Load()),
                        args=args, keywords=[])
        return ast.copy_location(call, node)
    def visit_Dict(self, node):
        self.generic_visit(node)
        if None not in node.keys:
            return node
        parts = []; cur_k = []; cur_v = []
        for k, v in zip(node.keys, node.values):
            if k is None:
                if cur_k:
                    parts.append(ast.Dict(keys=cur_k, values=cur_v)); cur_k = []; cur_v = []
                parts.append(v)
            else:
                cur_k.append(k); cur_v.append(v)
        if cur_k:
            parts.append(ast.Dict(keys=cur_k, values=cur_v))
        call = ast.Call(func=ast.Name(id='_dm', ctx=ast.Load()), args=parts, keywords=[])
        return ast.copy_location(call, node)
    _OSMAP = {('os', 'path', 'expanduser'): '_p_expanduser', ('os', 'path', 'join'): '_p_join',
              ('os', 'path', 'exists'): '_p_exists', ('os', 'makedirs'): '_makedirs', ('os', 'replace'): '_replace'}
    def _chain(self, n):
        parts = []
        while isinstance(n, ast.Attribute):
            parts.append(n.attr); n = n.value
        if isinstance(n, ast.Name):
            parts.append(n.id); return tuple(reversed(parts))
        return None
    def visit_Assign(self, node):
        self.generic_visit(node)
        # pas de scan : float(self.scan_time_ms) -> pas réel mesuré si eng.adaptive_dt est vrai
        if (len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'dt_ms'
                and isinstance(node.value, ast.Call) and self._chain(node.value.func) == ('float',)
                and node.value.args and self._chain(node.value.args[0]) == ('self', 'scan_time_ms')):
            node.value = ast.Call(func=ast.Name(id='_mp_dt', ctx=ast.Load()), args=[ast.Name(id='self', ctx=ast.Load())], keywords=[])
        return node
    def visit_Expr(self, node):
        self.generic_visit(node)
        if isinstance(node.value, ast.Call) and self._chain(node.value.func) == ('os', 'fsync'):
            return ast.copy_location(ast.Pass(), node)   # pas d'fsync en MicroPython : flush() + close() suffisent
        return node
    def visit_ImportFrom(self, node):
        if node.module == 'collections' and all(a.name == 'deque' for a in node.names):
            return [ast.copy_location(ast.Assign(targets=[ast.Name(id=a.asname or a.name, ctx=ast.Store())],
                                                  value=ast.Name(id='_Deque', ctx=ast.Load())), node)
                    for a in node.names]
        return node
    def visit_Call(self, node):
        self.generic_visit(node)
        ch = self._chain(node.func) if isinstance(node.func, (ast.Attribute, ast.Name)) else None
        if ch == ('open',):
            node.keywords = [k for k in node.keywords if k.arg not in ('encoding', 'errors', 'newline')]
        elif ch in (('json', 'dump'), ('json', 'dumps')):
            node.keywords = []
        elif (isinstance(node.func, ast.Attribute) and node.func.attr == 'keys' and not node.args
              and isinstance(node.func.value, ast.Call) and self._chain(node.func.value.func) == ('vars',)
              and len(node.func.value.args) == 1):
            node = ast.Call(func=ast.Name(id='dir', ctx=ast.Load()), args=node.func.value.args, keywords=[])   # vars(x).keys() -> dir(x)
        elif ch == ('sorted',):
            node.func = ast.Name(id='_ssorted', ctx=ast.Load())
        elif isinstance(node.func, ast.Attribute) and node.func.attr == 'sort' and not node.args:
            node = ast.Call(func=ast.Name(id='_ssort', ctx=ast.Load()), args=[node.func.value], keywords=node.keywords)
        elif ch == ('compile',):
            node.func = ast.Name(id='_cc', ctx=ast.Load())
        elif ch == ('exec',) and node.args and not (isinstance(node.args[0], ast.Call)
                and isinstance(node.args[0].func, ast.Name) and node.args[0].func.id == '_cc'):
            node.args[0] = ast.Call(func=ast.Name(id='_cc', ctx=ast.Load()),
                                    args=[node.args[0], ast.Constant('<exec>')], keywords=[])
        return node
    def visit_Attribute(self, node):
        self.generic_visit(node)
        ch = self._chain(node)
        if ch in self._OSMAP:
            return ast.copy_location(ast.Name(id=self._OSMAP[ch], ctx=ast.Load()), node)
        if isinstance(node.value, ast.Name) and node.value.id in ('time', '_t', '_time') and node.attr == 'monotonic':
            return ast.copy_location(ast.Name(id='_mono', ctx=ast.Load()), node)
        return node
    def visit_FunctionDef(self, node):
        self.generic_visit(node)
        node.returns = None
        for a in node.args.args + node.args.kwonlyargs + node.args.posonlyargs:
            a.annotation = None
        if node.args.vararg: node.args.vararg.annotation = None
        if node.args.kwarg: node.args.kwarg.annotation = None
        return node
    visit_AsyncFunctionDef = visit_FunctionDef
    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        if node.value is None:
            return None
        return ast.copy_location(ast.Assign(targets=[node.target], value=node.value), node)

def transform(src):
    tree = ast.parse(src)
    tree = T().visit(tree)
    ast.fix_missing_locations(tree)
    return HELPERS + ast.unparse(tree)

if __name__ == '__main__':
    open(sys.argv[2], 'w', encoding='utf-8').write(transform(open(sys.argv[1], encoding='utf-8').read()))
