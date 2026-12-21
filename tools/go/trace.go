package main

// Following values through the source: loops over lists, helper functions, constants and the wiring of interfaces.
// Whatever looks like a route and cannot be followed to the end becomes a Suspect; nothing is dropped in silence.

import (
	"go/ast"
	"go/token"
	"go/types"
	"os"
	"path"
	"sort"
	"strconv"
	"strings"

	"golang.org/x/tools/go/packages"
)

type Suspect struct {
	File       string   `json:"file"`
	Line       int      `json:"line"`
	Text       string   `json:"text"`
	Why        string   `json:"why"`
	InFunc     string   `json:"in_func"`
	Sure       bool     `json:"sure"`                 // a registration on a known router, so there is a route
	Route      string   `json:"route,omitempty"`      // "METHOD /path" when only the handler is unknown
	Candidates []string `json:"candidates,omitempty"` // methods that may be the handler
}

// value is an expression together with the place and the bindings it was found in.
type value struct {
	p   *packages.Package
	cur *types.Func
	e   ast.Expr
	env bindings
}

type bindings map[types.Object]value

type site struct {
	p    *packages.Package
	cur  *types.Func
	c    *ast.CallExpr
	stmt ast.Stmt
}

// context is one way to reach a call: an element of the list it loops over, or a caller of the helper around it.
type context struct {
	env bindings
	at  *site
}

type tracer struct {
	inits      map[types.Object][]value // every assignment; one means the value is known
	sites      map[*types.Func][]site
	impl       map[types.Object]map[*types.Named]bool // interface-typed variable, field, parameter or function result -> types that reach it
	edges      map[types.Object][]types.Object
	litIDs     map[*ast.FuncLit]string
	litCount   map[string]int
	wrapped    map[*types.Func]bool // helpers whose calls were followed to a router
	suspects   map[string]Suspect
	cands      []string
	handlerPos token.Pos
	unproven   bool // the handler is a value of the project that could not be followed
	maxValues  int
}

func newTracer() *tracer {
	return &tracer{inits: map[types.Object][]value{}, sites: map[*types.Func][]site{}, impl: map[types.Object]map[*types.Named]bool{}, edges: map[types.Object][]types.Object{},
		litIDs: map[*ast.FuncLit]string{}, litCount: map[string]int{}, wrapped: map[*types.Func]bool{}, suspects: map[string]Suspect{}, maxValues: 400}
}

func (a *analyzer) funcs(p *packages.Package, visit func(cur *types.Func, fd *ast.FuncDecl)) {
	for _, f := range p.Syntax {
		for _, d := range f.Decls {
			if fd, ok := d.(*ast.FuncDecl); ok && fd.Body != nil {
				cur, _ := p.TypesInfo.Defs[fd.Name].(*types.Func)
				visit(cur, fd)
			}
		}
	}
}

// wiring records assignments, call sites and which module types reach each interface value.
func (a *analyzer) wiring(p *packages.Package) {
	put := func(cur *types.Func, l, r ast.Expr) {
		if o := a.obj(p, l); o != nil {
			a.inits[o] = append(a.inits[o], value{p: p, cur: cur, e: r})
			if r != nil {
				a.reach(p, o, o.Type(), r)
			}
		}
	}
	for _, f := range p.Syntax {
		for _, d := range f.Decls {
			if g, ok := d.(*ast.GenDecl); ok {
				for _, s := range g.Specs {
					if v, ok := s.(*ast.ValueSpec); ok && len(v.Names) == len(v.Values) {
						for i := range v.Names {
							put(nil, v.Names[i], v.Values[i])
						}
					}
				}
			}
		}
	}
	a.funcs(p, func(cur *types.Func, fd *ast.FuncDecl) {
		var stmt ast.Stmt
		var lits []*ast.FuncLit
		ast.Inspect(fd.Body, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.ExprStmt:
				stmt = n
			case *ast.FuncLit:
				lits = append(lits, n)
			case *ast.AssignStmt:
				for i, l := range n.Lhs {
					switch {
					case n.Tok != token.ASSIGN && n.Tok != token.DEFINE:
						put(cur, l, nil)
					case len(n.Lhs) == len(n.Rhs):
						put(cur, l, n.Rhs[i])
					case i == 0 && len(n.Rhs) == 1:
						put(cur, l, n.Rhs[0])
					default:
						put(cur, l, nil)
					}
				}
			case *ast.ValueSpec:
				for i, l := range n.Names {
					if len(n.Names) == len(n.Values) {
						put(cur, l, n.Values[i])
					}
				}
			case *ast.RangeStmt:
				put(cur, n.Key, nil)
				put(cur, n.Value, nil)
			case *ast.KeyValueExpr:
				if k, ok := n.Key.(*ast.Ident); ok {
					if o, ok := p.TypesInfo.Uses[k].(*types.Var); ok && o.IsField() {
						a.reach(p, o, o.Type(), n.Value)
					}
				}
			case *ast.CompositeLit:
				if st := structOf(p.TypesInfo.TypeOf(n)); st != nil {
					for i, e := range n.Elts {
						if _, keyed := e.(*ast.KeyValueExpr); !keyed && i < st.NumFields() {
							a.reach(p, st.Field(i), st.Field(i).Type(), e)
						}
					}
				}
			case *ast.ReturnStmt:
				for _, l := range lits {
					if l.Pos() <= n.Pos() && n.End() <= l.End() {
						return true // returns from the inner function
					}
				}
				if cur != nil && len(n.Results) > 0 {
					if rs := cur.Type().(*types.Signature).Results(); rs.Len() > 0 {
						a.reach(p, cur, rs.At(0).Type(), n.Results[0])
					}
				}
			case *ast.CallExpr:
				if f, ok := a.obj(p, unindex(n.Fun)).(*types.Func); ok {
					f = a.concrete(f.Origin())
					if a.fns[f] != nil {
						s := site{p: p, cur: cur, c: n, stmt: n2stmt(n, stmt)}
						a.sites[f] = append(a.sites[f], s)
						ps := f.Type().(*types.Signature).Params()
						for i := 0; i < ps.Len() && i < len(n.Args); i++ {
							a.reach(p, ps.At(i), ps.At(i).Type(), n.Args[i])
						}
					}
				}
			}
			return true
		})
	})
}

func n2stmt(c *ast.CallExpr, s ast.Stmt) ast.Stmt {
	if s != nil && s.Pos() <= c.Pos() && c.End() <= s.End() {
		return s
	}
	return nil
}

func unindex(e ast.Expr) ast.Expr {
	if ix, ok := e.(*ast.IndexExpr); ok {
		return ix.X
	}
	return e
}

func structOf(t types.Type) *types.Struct {
	if t == nil {
		return nil
	}
	t = types.Unalias(t)
	if pt, ok := t.Underlying().(*types.Pointer); ok {
		t = pt.Elem()
	}
	st, _ := t.Underlying().(*types.Struct)
	return st
}

func (a *analyzer) moduleType(t types.Type) *types.Named {
	if t == nil {
		return nil
	}
	t = types.Unalias(t)
	if pt, ok := t.(*types.Pointer); ok {
		t = types.Unalias(pt.Elem())
	}
	if n, ok := t.(*types.Named); ok && !types.IsInterface(n) && a.modPkgs[n.Obj().Pkg()] != nil {
		return n
	}
	return nil
}

func (a *analyzer) reach(p *packages.Package, dst types.Object, t types.Type, v ast.Expr) {
	if !types.IsInterface(t) {
		return
	}
	if n := a.moduleType(p.TypesInfo.TypeOf(v)); n != nil {
		if a.impl[dst] == nil {
			a.impl[dst] = map[*types.Named]bool{}
		}
		a.impl[dst][n] = true
	} else if src := a.source(p, v); src != nil && src != dst {
		a.edges[dst] = append(a.edges[dst], src)
	}
}

// source is the variable, field or function whose value an expression has.
func (a *analyzer) source(p *packages.Package, e ast.Expr) types.Object {
	if c, ok := e.(*ast.CallExpr); ok {
		if f, ok := a.obj(p, unindex(c.Fun)).(*types.Func); ok {
			return a.concrete(f.Origin())
		}
		return nil
	}
	return a.obj(p, e)
}

func (a *analyzer) settle() {
	for changed, i := true, 0; changed && i < 20; i++ {
		changed = false
		for dst, srcs := range a.edges {
			for _, s := range srcs {
				for n := range a.impl[s] {
					if a.impl[dst] == nil {
						a.impl[dst] = map[*types.Named]bool{}
					}
					if !a.impl[dst][n] {
						a.impl[dst][n], changed = true, true
					}
				}
			}
		}
	}
}

// follow goes from a name to the expression that gives it its value, as far as that is certain.
func (a *analyzer) follow(v value, calls bool, depth int) value {
	if depth > 12 || v.e == nil {
		return v
	}
	info := v.p.TypesInfo
	switch x := v.e.(type) {
	case *ast.ParenExpr:
		v.e = x.X
		return a.follow(v, calls, depth+1)
	case *ast.UnaryExpr:
		if x.Op == token.AND {
			v.e = x.X
			return a.follow(v, calls, depth+1)
		}
	case *ast.Ident:
		o := a.obj(v.p, x)
		if b, ok := v.env[o]; ok {
			return a.follow(b, calls, depth+1)
		}
		return a.known(v, o, calls, depth)
	case *ast.SelectorExpr:
		o, ok := info.Uses[x.Sel].(*types.Var)
		if !ok {
			return v
		}
		if !o.IsField() {
			return a.known(v, o, calls, depth)
		}
		base := a.follow(value{v.p, v.cur, x.X, v.env}, true, depth+1)
		if lit, ok := base.e.(*ast.CompositeLit); ok {
			if f := field(base.p, lit, o.Name()); f != nil {
				return a.follow(value{base.p, base.cur, f, base.env}, calls, depth+1)
			}
		}
	case *ast.CallExpr:
		if !calls {
			return v
		}
		f, _ := a.obj(v.p, unindex(x.Fun)).(*types.Func)
		if f == nil {
			return v
		}
		f = a.concrete(f.Origin())
		fn := a.fns[f]
		if fn == nil {
			return v
		}
		var ret *ast.ReturnStmt
		n := 0
		ast.Inspect(fn.body, func(y ast.Node) bool {
			if _, ok := y.(*ast.FuncLit); ok {
				return false
			}
			if r, ok := y.(*ast.ReturnStmt); ok {
				ret, n = r, n+1
			}
			return true
		})
		if n != 1 || len(ret.Results) == 0 {
			return v
		}
		return a.follow(value{fn.pkg, f, ret.Results[0], a.bind(f, site{p: v.p, cur: v.cur, c: x}, v.env)}, calls, depth+1)
	}
	return v
}

func (a *analyzer) known(v value, o types.Object, calls bool, depth int) value {
	if o == nil || len(a.inits[o]) != 1 || a.inits[o][0].e == nil {
		return v
	}
	i := a.inits[o][0]
	if i.cur == v.cur && i.cur != nil {
		i.env = v.env
	}
	return a.follow(i, calls, depth+1)
}

// bind gives the parameters and the receiver of f the arguments of one call.
func (a *analyzer) bind(f *types.Func, s site, env bindings) bindings {
	out := bindings{}
	sig := f.Type().(*types.Signature)
	for i := 0; i < sig.Params().Len() && i < len(s.c.Args); i++ {
		if !sig.Variadic() || i < sig.Params().Len()-1 {
			out[sig.Params().At(i)] = value{s.p, s.cur, s.c.Args[i], env}
		}
	}
	if x, ok := s.c.Fun.(*ast.SelectorExpr); ok && sig.Recv() != nil {
		out[sig.Recv()] = value{s.p, s.cur, x.X, env}
	}
	return out
}

func field(p *packages.Package, lit *ast.CompositeLit, name string) ast.Expr {
	st := structOf(p.TypesInfo.TypeOf(lit))
	if st == nil {
		return nil
	}
	for i, e := range lit.Elts {
		if kv, ok := e.(*ast.KeyValueExpr); ok {
			if k, ok := kv.Key.(*ast.Ident); ok && k.Name == name {
				return kv.Value
			}
		} else if i < st.NumFields() && st.Field(i).Name() == name {
			return e
		}
	}
	return nil
}

// text evaluates a string expression.
func (a *analyzer) text(v value, depth int) (string, bool) {
	if v.e == nil || depth > 12 {
		return "", false
	}
	if s, ok := a.str(v.p, v.e); ok {
		return s, true
	}
	if tv, ok := v.p.TypesInfo.Types[v.e]; ok && tv.Value != nil {
		return strings.Trim(tv.Value.ExactString(), `"`), true
	}
	at := func(e ast.Expr) (string, bool) { return a.text(value{v.p, v.cur, e, v.env}, depth+1) }
	all := func(es []ast.Expr) ([]string, bool) {
		out := []string{}
		for _, e := range es {
			s, ok := at(e)
			if !ok {
				return nil, false
			}
			out = append(out, s)
		}
		return out, true
	}
	switch x := v.e.(type) {
	case *ast.ParenExpr:
		return at(x.X)
	case *ast.BinaryExpr:
		if x.Op == token.ADD {
			l, ok1 := at(x.X)
			r, ok2 := at(x.Y)
			return l + r, ok1 && ok2
		}
		return "", false
	case *ast.CallExpr:
		if tv, ok := v.p.TypesInfo.Types[x.Fun]; ok && tv.IsType() && len(x.Args) == 1 {
			if b, ok := tv.Type.Underlying().(*types.Basic); ok && b.Info()&types.IsString != 0 {
				return at(x.Args[0])
			}
			return "", false
		}
		if f, ok := a.obj(v.p, x.Fun).(*types.Func); ok && !x.Ellipsis.IsValid() {
			switch f.FullName() {
			case "path.Join":
				if s, ok := all(x.Args); ok {
					return path.Join(s...), true
				}
				return "", false
			case "strings.ToLower", "strings.ToUpper":
				if s, ok := at(x.Args[0]); ok {
					if f.Name() == "ToLower" {
						return strings.ToLower(s), true
					}
					return strings.ToUpper(s), true
				}
				return "", false
			case "fmt.Sprintf":
				s, ok := all(x.Args)
				if !ok {
					return "", false
				}
				out := s[0]
				for _, r := range s[1:] {
					i := -1
					for _, verb := range []string{"%s", "%v", "%d"} {
						if j := strings.Index(out, verb); j >= 0 && (i < 0 || j < i) {
							i = j
						}
					}
					if i < 0 {
						return "", false
					}
					out = out[:i] + strings.ReplaceAll(r, "%", "\x01") + out[i+2:]
				}
				return strings.ReplaceAll(out, "\x01", "%"), !strings.Contains(out, "%")
			}
		}
	}
	if n := a.follow(v, true, 0); n.e != v.e {
		return a.text(n, depth+1)
	}
	return "", false
}

// loops gives one set of bindings for each element of the lists that the loops around a position go over.
func (a *analyzer) loops(p *packages.Package, cur *types.Func, at ast.Node, env bindings) []bindings {
	out := []bindings{env}
	fn := a.fns[cur]
	if cur == nil || fn == nil {
		return out
	}
	ast.Inspect(fn.body, func(n ast.Node) bool {
		r, ok := n.(*ast.RangeStmt)
		if !ok || r.Body.Pos() > at.Pos() || at.End() > r.Body.End() {
			return true
		}
		var next []bindings
		for _, b := range out {
			l := a.follow(value{p, cur, r.X, b}, true, 0)
			lit, ok := l.e.(*ast.CompositeLit)
			if !ok || structOf(l.p.TypesInfo.TypeOf(lit)) != nil {
				next = append(next, b)
				continue
			}
			_, isMap := l.p.TypesInfo.TypeOf(lit).Underlying().(*types.Map)
			for _, e := range lit.Elts {
				nb := bindings{}
				for k, v := range b {
					nb[k] = v
				}
				var k ast.Expr
				if kv, ok := e.(*ast.KeyValueExpr); ok {
					k, e = kv.Key, kv.Value
				}
				if o := a.obj(p, r.Key); r.Key != nil && o != nil && isMap {
					nb[o] = value{l.p, l.cur, k, l.env}
				}
				if r.Value != nil {
					if o := a.obj(p, r.Value); o != nil {
						nb[o] = value{l.p, l.cur, e, l.env}
					}
				}
				if next = append(next, nb); len(next) >= a.maxValues {
					break
				}
			}
		}
		out = next
		return true
	})
	return out
}

// callers gives the ways to reach a position through the calls of the function around it.
func (a *analyzer) callers(p *packages.Package, cur *types.Func, at ast.Node, depth int) (out []context) {
	for i := range a.sites[cur] {
		s := a.sites[cur][i]
		if s.cur == cur {
			continue
		}
		var outer []bindings
		if depth > 0 && a.usesParams(s.p, s.cur, s.c) && len(a.sites[s.cur]) > 0 {
			for _, c := range a.callers(s.p, s.cur, s.c, depth-1) {
				outer = append(outer, c.env)
			}
		} else {
			outer = a.loops(s.p, s.cur, s.c, nil)
		}
		for _, env := range outer {
			for _, e := range a.loops(p, cur, at, a.bind(cur, s, env)) {
				if out = append(out, context{env: e, at: &s}); len(out) >= a.maxValues {
					return
				}
			}
		}
	}
	return
}

// usesParams tells whether the arguments of a call, or the value it is called on, come from the function around it.
func (a *analyzer) usesParams(p *packages.Package, cur *types.Func, n ast.Node) (yes bool) {
	if cur == nil {
		return false
	}
	sig := cur.Type().(*types.Signature)
	ast.Inspect(n, func(x ast.Node) bool {
		if id, ok := x.(*ast.Ident); ok {
			if o := p.TypesInfo.Uses[id]; o != nil {
				yes = yes || o == sig.Recv()
				for i := 0; i < sig.Params().Len(); i++ {
					yes = yes || o == sig.Params().At(i)
				}
			}
		}
		return true
	})
	return
}

// texts gives all values of a string expression, or none if one of them is unknown.
func (a *analyzer) texts(p *packages.Package, cur *types.Func, at ast.Node, e ast.Expr) []string {
	try := func(cs []context) []string {
		seen, out := map[string]bool{}, []string{}
		for _, c := range cs {
			s, ok := a.text(value{p, cur, e, c.env}, 0)
			if !ok {
				return nil
			}
			if !seen[s] {
				seen[s], out = true, append(out, s)
			}
		}
		return out
	}
	var cs []context
	for _, b := range a.loops(p, cur, at, nil) {
		cs = append(cs, context{env: b})
	}
	if out := try(cs); len(out) > 0 {
		return out
	}
	return try(a.callers(p, cur, at, 2))
}

// method finds the module method behind a call on an interface value, if the wiring leaves only one.
func (a *analyzer) method(v value, x ast.Expr, name string) *types.Func {
	lookup := func(t types.Type) *types.Func {
		if types.IsInterface(t) {
			return nil
		}
		if _, ok := types.Unalias(t).(*types.Named); ok {
			t = types.NewPointer(t)
		}
		m, _, _ := types.LookupFieldOrMethod(t, true, v.p.Types, name)
		if f, ok := m.(*types.Func); ok && a.fns[f.Origin()] != nil {
			return f.Origin()
		}
		return nil
	}
	b := a.follow(value{v.p, v.cur, x, v.env}, true, 0)
	if t := b.p.TypesInfo.TypeOf(b.e); t != nil {
		if f := lookup(t); f != nil {
			return f
		}
	}
	found := map[*types.Func]bool{}
	for _, o := range []types.Object{a.source(b.p, b.e), a.source(v.p, x)} {
		for n := range a.impl[o] {
			if f := lookup(n); f != nil {
				found[f] = true
			}
		}
		if len(found) > 0 {
			break
		}
	}
	if len(found) == 0 {
		if i, ok := v.p.TypesInfo.TypeOf(x).Underlying().(*types.Interface); ok && i.NumMethods() > 0 {
			for _, n := range a.named {
				if !types.IsInterface(n) && n.TypeParams().Len() == 0 && types.Implements(types.NewPointer(n), i) {
					if f := lookup(n); f != nil {
						found[f] = true
					}
				}
			}
			if len(found) == 1 {
				found[nil] = true // the only candidate, but nothing shows that it is used here
			}
		}
	}
	for f := range found {
		if len(found) == 1 {
			return f
		}
		if f != nil {
			a.cands = append(a.cands, a.ids[f])
		}
	}
	sort.Strings(a.cands)
	return nil
}

func (a *analyzer) suspect(p *packages.Package, cur *types.Func, n ast.Node, s Suspect) {
	file, pos := a.rel(n.Pos())
	end := a.fset.Position(n.End()).Offset
	s.File, s.Line = file, pos.Line
	if src, err := os.ReadFile(a.fset.Position(n.Pos()).Filename); err == nil && pos.Offset <= end && end <= len(src) {
		s.Text = strings.Join(strings.Fields(string(src[pos.Offset:end])), " ")
		if len(s.Text) > 240 {
			s.Text = s.Text[:240]
		}
	}
	if cur != nil {
		s.InFunc = a.ids[cur]
	}
	a.suspects[file+":"+strconv.Itoa(pos.Line)+":"+strconv.Itoa(pos.Column)+" "+s.Route] = s
}

// looksLikeRoutes finds registrations on routers the scanner does not know, and code that compares the request path itself.
func (a *analyzer) looksLikeRoutes(p *packages.Package) {
	a.funcs(p, func(cur *types.Func, fd *ast.FuncDecl) {
		paths := func(es ...ast.Expr) bool {
			for _, e := range es {
				if s, ok := a.str(p, e); ok && len(s) > 1 && s[0] == '/' && !a.hasPath(s) {
					return true
				}
			}
			return false
		}
		apart := false
		ast.Inspect(fd.Body, func(n ast.Node) bool {
			const compares = "the code compares the request path itself"
			takesApart := func(n ast.Node, e ast.Expr) {
				if !apart && !a.servesOne(cur) && a.requestPath(p, cur, e) {
					apart = true // once for each function
					a.suspect(p, cur, n, Suspect{Why: "the code takes the request path apart itself"})
				}
			}
			switch n := n.(type) {
			case *ast.AssignStmt:
				for i, l := range n.Lhs {
					if s, ok := l.(*ast.SelectorExpr); ok && s.Sel.Name == "Path" && i < len(n.Rhs) && !a.servesOne(cur) && ofRequest(p, s.X) {
						a.suspect(p, cur, n, Suspect{Why: "the code changes the request path before it passes the request on, so the routes behind it have another path outside"})
					}
				}
			case *ast.BinaryExpr:
				if n.Op == token.EQL && (a.requestPath(p, cur, n.X) && paths(n.Y) || a.requestPath(p, cur, n.Y) && paths(n.X)) {
					a.suspect(p, cur, n, Suspect{Why: compares})
				}
			case *ast.SwitchStmt:
				if n.Tag != nil && a.requestPath(p, cur, n.Tag) {
					for _, c := range n.Body.List {
						if cc := c.(*ast.CaseClause); paths(cc.List...) {
							a.suspect(p, cur, cc, Suspect{Why: compares})
						}
					}
				}
			case *ast.CallExpr:
				f, _ := a.obj(p, unindex(n.Fun)).(*types.Func)
				if f == nil || f.Pkg() == nil {
					return true
				}
				if (f.FullName() == "strings.HasPrefix" || f.FullName() == "strings.CutPrefix") && a.requestPath(p, cur, n.Args[0]) && paths(n.Args[1]) {
					a.suspect(p, cur, n, Suspect{Why: compares})
					return true
				}
				switch f.FullName() {
				case "strings.Split", "strings.SplitN", "strings.Cut", "strings.CutPrefix", "strings.TrimPrefix", "strings.FieldsFunc":
					takesApart(n, n.Args[0])
				}
				if recv := f.Type().(*types.Signature).Recv(); recv != nil && strings.HasSuffix(recv.Type().String(), "regexp.Regexp") && len(n.Args) > 0 {
					takesApart(n, n.Args[0])
				}
				own := a.fns[a.concrete(f.Origin())] != nil || a.modPkgs[f.Pkg()] != nil
				if !own && !strings.Contains(strings.SplitN(f.Pkg().Path(), "/", 2)[0], ".") { // standard library
					return true
				}
				if a.wrapped[a.concrete(f.Origin())] || len(n.Args) < 2 {
					return true
				}
				if s, ok := n.Fun.(*ast.SelectorExpr); ok && a.routerKind(p, s.X) != "" && verbs[s.Sel.Name] != "" {
					return true // handled with the routes
				}
				handler := false
				for _, arg := range n.Args {
					handler = handler || isHandler(p.TypesInfo.TypeOf(arg))
				}
				if name := strings.ToLower(f.Name()); paths(n.Args...) && (handler || strings.Contains(name, "route")) {
					a.suspect(p, cur, n, Suspect{Why: "it looks like a registration on a router the scanner does not know"})
				}
			}
			return true
		})
	})
}

// ofRequest recognises the URL of a request, not one that the code builds for a link.
func ofRequest(p *packages.Package, e ast.Expr) bool {
	s, ok := e.(*ast.SelectorExpr)
	return ok && s.Sel.Name == "URL" && strings.HasSuffix(types.TypeString(typeOr(p.TypesInfo.TypeOf(s.X)), nil), "net/http.Request")
}

// servesOne: a handler that is registered for one path may take that path apart to read a value; this is no routing.
func (a *analyzer) servesOne(cur *types.Func) bool {
	found := false
	for _, r := range a.res.Routes {
		if r.Handler == a.ids[cur] {
			if strings.HasSuffix(r.Path, "/") {
				return false
			}
			found = true
		}
	}
	return found
}

func (a *analyzer) hasPath(s string) bool {
	for _, r := range a.res.Routes {
		if r.Path == normPath(s) {
			return true
		}
	}
	return false
}

// isHandler: a function that takes a request or a context, or a value with ServeHTTP.
func isHandler(t types.Type) bool {
	if t == nil || !isFuncLike(t) {
		return false
	}
	sig, ok := t.Underlying().(*types.Signature)
	if !ok {
		return true
	}
	for i := 0; i < sig.Params().Len(); i++ {
		s := types.TypeString(sig.Params().At(i).Type(), nil)
		if isHTTPType(sig.Params().At(i).Type()) || strings.HasSuffix(s, "Context") || strings.HasSuffix(s, "Ctx") || strings.HasSuffix(s, "Request") {
			return s != "context.Context" || sig.Params().Len() > 1
		}
	}
	return false
}

// requestPath recognises r.URL.Path, ctx.Path(), a variable that holds one of them and a parameter that receives one.
func (a *analyzer) requestPath(p *packages.Package, cur *types.Func, e ast.Expr) bool {
	return a.pathFrom(p, cur, e, 3)
}

func (a *analyzer) pathFrom(p *packages.Package, cur *types.Func, e ast.Expr, depth int) bool {
	v := a.follow(value{p, cur, e, nil}, false, 0)
	yes := false
	if id, ok := v.e.(*ast.Ident); ok && v.cur != nil && depth > 0 {
		ps := v.cur.Type().(*types.Signature).Params()
		for i := 0; i < ps.Len(); i++ {
			if ps.At(i) == a.obj(v.p, id) {
				for _, s := range a.sites[v.cur] {
					if i < len(s.c.Args) && a.pathFrom(s.p, s.cur, s.c.Args[i], depth-1) {
						return true
					}
				}
			}
		}
	}
	ast.Inspect(v.e, func(n ast.Node) bool {
		if s, ok := n.(*ast.SelectorExpr); ok {
			t := v.p.TypesInfo.TypeOf(s.X)
			if t == nil {
				return true
			}
			name := types.TypeString(t, nil)
			yes = yes || s.Sel.Name == "Path" && (strings.HasSuffix(name, "net/url.URL") || strings.HasSuffix(name, "Ctx") || strings.HasSuffix(name, "Context")) || s.Sel.Name == "RequestURI" && strings.HasSuffix(name, "net/http.Request")
		}
		return true
	})
	return yes
}
