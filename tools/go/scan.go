package main

import (
	"fmt"
	"go/ast"
	"go/constant"
	"go/token"
	"go/types"
	"path/filepath"
	"reflect"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"golang.org/x/tools/go/packages"
)

type Decl struct {
	ID        string   `json:"id"`
	Name      string   `json:"name"`
	Recv      string   `json:"recv,omitempty"`
	Kind      string   `json:"kind"`
	Pkg       string   `json:"pkg"`
	PkgName   string   `json:"pkg_name"`
	File      string   `json:"file"`
	Line      int      `json:"line"`
	Start     int      `json:"start"`     // byte offset of the declaration, after its doc comment
	DocStart  int      `json:"doc_start"` // -1 without a doc comment
	End       int      `json:"end"`
	Signature string   `json:"signature,omitempty"`
	Doc       string   `json:"doc,omitempty"`
	Exported  bool     `json:"exported"`
	Value     string   `json:"value,omitempty"`
	Refs      []string `json:"refs"`
}

type Field struct {
	Name     string   `json:"name"`
	JSON     string   `json:"json"`
	Optional bool     `json:"optional"`
	Type     string   `json:"type"`
	TypeID   string   `json:"type_id,omitempty"`
	List     bool     `json:"list,omitempty"`
	Any      bool     `json:"any,omitempty"`
	Variants []string `json:"variants,omitempty"`
	Doc      string   `json:"doc,omitempty"`
}

type TypeInfo struct {
	ID     string  `json:"id"`
	Name   string  `json:"name"`
	SwagID string  `json:"swag_id"`
	Fields []Field `json:"fields"`
}

type Route struct {
	Method    string `json:"method"`
	Path      string `json:"path"`
	Raw       string `json:"raw"`
	Handler   string `json:"handler"`
	Literal   bool   `json:"literal,omitempty"`
	File      string `json:"file"`
	Line      int    `json:"line"`
	StmtStart int    `json:"stmt_start"`
	InFunc    string `json:"in_func"`
	Framework string `json:"framework"`
}

type Param struct {
	Name    string  `json:"name"`
	In      string  `json:"in"`
	Default *string `json:"default,omitempty"`
	Source  string  `json:"source"`
}

type Response struct {
	Status  int      `json:"status"`
	TypeID  string   `json:"type_id,omitempty"`
	SwagID  string   `json:"swag_id,omitempty"`
	List    bool     `json:"list,omitempty"`
	Keys    []string `json:"keys,omitempty"`
	Strings []string `json:"strings,omitempty"`
	Plain   bool     `json:"plain,omitempty"`
	Source  string   `json:"source"`
}

type Handler struct {
	Params    []Param    `json:"params"`
	BodyType  string     `json:"body_type,omitempty"`
	BodySwag  string     `json:"body_swag,omitempty"`
	Responses []Response `json:"responses"`
	Methods   []string   `json:"methods,omitempty"`
	Reach     []string   `json:"reach"`
}

type Env struct {
	Name    string  `json:"name"`
	Default *string `json:"default,omitempty"`
	Source  string  `json:"source"`
}

type Result struct {
	Lang     string              `json:"lang"`
	Module   string              `json:"module"`
	GoVer    string              `json:"go_version"`
	Errors   []string            `json:"errors"`
	Decls    []*Decl             `json:"decls"`
	Types    map[string]TypeInfo `json:"types"`
	Routes   []Route             `json:"routes"`
	Handlers map[string]*Handler `json:"handlers"`
	Env      []Env               `json:"env"`
	Mains    []string            `json:"mains"`
	Suspects []Suspect           `json:"suspects"`
}

type fn struct {
	id   string
	obj  *types.Func
	body *ast.BlockStmt
	typ  *ast.FuncType
	pkg  *packages.Package
}

type analyzer struct {
	*tracer
	root      string
	fset      *token.FileSet
	res       *Result
	ids       map[types.Object]string
	fns       map[types.Object]*fn
	byID      map[string]*fn
	lits      map[string]*fn
	prefix    map[types.Object]map[string]bool // router variable or parameter -> prefixes
	fnPrefix  map[types.Object]map[string]bool // function returning a mounted router
	variants  map[types.Object]map[string]bool // interface-typed field -> concrete module types
	fieldFlow map[types.Object][]types.Object
	named     []*types.Named
	modPkgs   map[*types.Package]*packages.Package
}

func scan(dir string) (*Result, error) {
	root, err := filepath.Abs(dir)
	if err != nil {
		return nil, err
	}
	if r, e := filepath.EvalSymlinks(root); e == nil {
		root = r
	}
	fset := token.NewFileSet()
	cfg := &packages.Config{Mode: packages.NeedName | packages.NeedFiles | packages.NeedCompiledGoFiles | packages.NeedSyntax |
		packages.NeedTypes | packages.NeedTypesInfo | packages.NeedTypesSizes | packages.NeedImports | packages.NeedModule, Dir: root, Fset: fset}
	pkgs, err := packages.Load(cfg, "./...")
	if err != nil {
		return nil, err
	}
	a := &analyzer{tracer: newTracer(), root: root, fset: fset, ids: map[types.Object]string{}, fns: map[types.Object]*fn{}, byID: map[string]*fn{}, lits: map[string]*fn{},
		prefix: map[types.Object]map[string]bool{}, fnPrefix: map[types.Object]map[string]bool{}, variants: map[types.Object]map[string]bool{},
		fieldFlow: map[types.Object][]types.Object{}, modPkgs: map[*types.Package]*packages.Package{},
		res: &Result{Lang: "go", Errors: []string{}, Decls: []*Decl{}, Types: map[string]TypeInfo{}, Routes: []Route{}, Handlers: map[string]*Handler{}, Env: []Env{}, Mains: []string{}, Suspects: []Suspect{}}}
	sort.Slice(pkgs, func(i, j int) bool { return pkgs[i].PkgPath < pkgs[j].PkgPath })
	for _, p := range pkgs {
		if p.Module != nil && a.res.Module == "" {
			a.res.Module, a.res.GoVer = p.Module.Path, p.Module.GoVersion
		}
		for _, e := range p.Errors {
			if len(a.res.Errors) < 20 {
				a.res.Errors = append(a.res.Errors, e.Error())
			}
		}
		if p.Types != nil {
			a.modPkgs[p.Types] = p
		}
	}
	for _, p := range pkgs {
		a.collect(p)
	}
	for _, p := range pkgs {
		a.refs(p)
		a.flows(p)
	}
	a.resolveVariants()
	a.collectTypes()
	ownPkgs = a.modPkgs
	for _, p := range pkgs {
		a.wiring(p)
	}
	a.settle()
	for i := 0; i < 5; i++ { // router prefixes travel through calls; a few rounds reach a fixpoint
		a.res.Routes = a.res.Routes[:0]
		a.suspects = map[string]Suspect{}
		for _, p := range pkgs {
			a.routes(p)
		}
	}
	a.dedupeRoutes()
	for _, p := range pkgs {
		a.looksLikeRoutes(p)
	}
	for _, s := range a.suspects {
		a.res.Suspects = append(a.res.Suspects, s)
	}
	sort.Slice(a.res.Suspects, func(i, j int) bool {
		x, y := a.res.Suspects[i], a.res.Suspects[j]
		return x.File < y.File || x.File == y.File && (x.Line < y.Line || x.Line == y.Line && x.Route < y.Route)
	})
	for _, r := range a.res.Routes {
		if _, ok := a.res.Handlers[r.Handler]; !ok && r.Handler != "" {
			a.res.Handlers[r.Handler] = a.handler(r.Handler)
		}
	}
	for o, x := range a.fns {
		sig := o.Type().(*types.Signature)
		for i := 0; i < sig.Params().Len(); i++ {
			if _, ok := a.res.Handlers[x.id]; !ok && isHTTPType(sig.Params().At(i).Type()) {
				a.res.Handlers[x.id] = a.handler(x.id)
			}
		}
	}
	a.env(pkgs)
	sort.Slice(a.res.Decls, func(i, j int) bool { return a.res.Decls[i].ID < a.res.Decls[j].ID })
	return a.res, nil
}

func (a *analyzer) rel(pos token.Pos) (string, token.Position) {
	p := a.fset.PositionFor(pos, false)
	r, err := filepath.Rel(a.root, p.Filename)
	if err != nil || strings.HasPrefix(r, "..") {
		return "", p
	}
	return filepath.ToSlash(r), p
}

func (a *analyzer) collect(p *packages.Package) {
	for _, f := range p.Syntax {
		file, _ := a.rel(f.Package)
		if file == "" {
			continue
		}
		dir := filepath.ToSlash(filepath.Dir(file))
		add := func(name, recv, kind string, n ast.Node, doc *ast.CommentGroup, obj types.Object) *Decl {
			id := dir + "#" + name
			if recv != "" {
				id = dir + "#" + recv + "." + name
			}
			if name == "_" || name == "init" {
				_, pos := a.rel(n.Pos())
				id = fmt.Sprintf("%s@%s:%d", id, filepath.Base(file), pos.Line)
			}
			_, s := a.rel(n.Pos())
			_, e := a.rel(n.End())
			d := &Decl{ID: id, Name: name, Recv: recv, Kind: kind, Pkg: dir, PkgName: p.Name, File: file, Line: s.Line, Start: s.Offset, DocStart: -1, End: e.Offset, Exported: ast.IsExported(name), Refs: []string{}}
			if doc != nil {
				_, ds := a.rel(doc.Pos())
				d.DocStart, d.Doc = ds.Offset, strings.TrimSpace(doc.Text())
			}
			if obj != nil {
				a.ids[obj] = id
				if fo, ok := obj.(*types.Func); ok {
					d.Signature = types.TypeString(fo.Type(), types.RelativeTo(p.Types))
				}
				if c, ok := obj.(*types.Const); ok && c.Val() != nil {
					d.Value = c.Val().ExactString()
				}
			}
			a.res.Decls = append(a.res.Decls, d)
			return d
		}
		for _, d := range f.Decls {
			switch d := d.(type) {
			case *ast.FuncDecl:
				recv := ""
				if d.Recv != nil && len(d.Recv.List) > 0 {
					recv = recvName(d.Recv.List[0].Type)
				}
				obj := p.TypesInfo.Defs[d.Name]
				dd := add(d.Name.Name, recv, "func", d, d.Doc, obj)
				if recv != "" {
					dd.Kind = "method"
				}
				if fo, ok := obj.(*types.Func); ok && d.Body != nil {
					x := &fn{id: dd.ID, obj: fo, body: d.Body, typ: d.Type, pkg: p}
					a.fns[fo], a.byID[dd.ID] = x, x
				}
				if p.Name == "main" && d.Name.Name == "main" && d.Recv == nil {
					a.res.Mains = append(a.res.Mains, dir)
				}
			case *ast.GenDecl:
				for _, s := range d.Specs {
					var node ast.Node = s
					doc := d.Doc
					if !d.Lparen.IsValid() {
						node = d
					}
					switch s := s.(type) {
					case *ast.TypeSpec:
						if s.Doc != nil {
							doc = s.Doc
						}
						obj := p.TypesInfo.Defs[s.Name]
						add(s.Name.Name, "", "type", node, doc, obj)
						if obj != nil {
							if n, ok := obj.Type().(*types.Named); ok {
								a.named = append(a.named, n)
							}
						}
					case *ast.ValueSpec:
						if s.Doc != nil {
							doc = s.Doc
						}
						for _, n := range s.Names {
							add(n.Name, "", strings.ToLower(d.Tok.String()), node, doc, p.TypesInfo.Defs[n])
						}
					}
				}
			}
		}
	}
}

func recvName(e ast.Expr) string {
	switch e := e.(type) {
	case *ast.StarExpr:
		return recvName(e.X)
	case *ast.Ident:
		return e.Name
	case *ast.IndexExpr:
		return recvName(e.X)
	case *ast.IndexListExpr:
		return recvName(e.X)
	}
	return "?"
}

func (a *analyzer) refs(p *packages.Package) {
	byID := map[string]*Decl{}
	for _, d := range a.res.Decls {
		byID[d.ID] = d
	}
	for _, f := range p.Syntax {
		for _, d := range f.Decls {
			visit := func(objs []types.Object, n ast.Node) {
				set := map[string]bool{}
				ast.Inspect(n, func(x ast.Node) bool {
					if id, ok := x.(*ast.Ident); ok {
						if o := p.TypesInfo.Uses[id]; o != nil {
							if v, ok := a.ids[origin(o)]; ok {
								set[v] = true
							}
						}
					}
					return true
				})
				for _, o := range objs {
					if dd := byID[a.ids[o]]; dd != nil {
						for r := range set {
							if r != dd.ID {
								dd.Refs = append(dd.Refs, r)
							}
						}
						sort.Strings(dd.Refs)
					}
				}
			}
			switch d := d.(type) {
			case *ast.FuncDecl:
				visit([]types.Object{p.TypesInfo.Defs[d.Name]}, d)
			case *ast.GenDecl:
				for _, s := range d.Specs {
					switch s := s.(type) {
					case *ast.TypeSpec:
						visit([]types.Object{p.TypesInfo.Defs[s.Name]}, s)
					case *ast.ValueSpec:
						var os []types.Object
						for _, n := range s.Names {
							os = append(os, p.TypesInfo.Defs[n])
						}
						visit(os, s)
					}
				}
			}
		}
	}
}

func origin(o types.Object) types.Object {
	switch x := o.(type) {
	case *types.Func:
		return x.Origin()
	case *types.Var:
		return x.Origin()
	}
	return o
}

// flows records which concrete module types reach interface-typed struct fields.
func (a *analyzer) flows(p *packages.Package) {
	assign := func(dst types.Object, v ast.Expr) {
		if dst == nil {
			return
		}
		if _, ok := dst.Type().Underlying().(*types.Interface); !ok {
			return
		}
		if t := p.TypesInfo.TypeOf(v); t != nil {
			if id := a.structID(t); id != "" {
				if a.variants[dst] == nil {
					a.variants[dst] = map[string]bool{}
				}
				a.variants[dst][id] = true
				return
			}
		}
		if s, ok := v.(*ast.SelectorExpr); ok {
			if src := p.TypesInfo.Uses[s.Sel]; src != nil {
				a.fieldFlow[dst] = append(a.fieldFlow[dst], src)
			}
		}
	}
	for _, f := range p.Syntax {
		ast.Inspect(f, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.KeyValueExpr:
				if k, ok := n.Key.(*ast.Ident); ok {
					if o, ok := p.TypesInfo.Uses[k].(*types.Var); ok && o.IsField() {
						assign(o, n.Value)
					}
				}
			case *ast.AssignStmt:
				if len(n.Lhs) == len(n.Rhs) {
					for i, l := range n.Lhs {
						if s, ok := l.(*ast.SelectorExpr); ok {
							if o, ok := p.TypesInfo.Uses[s.Sel].(*types.Var); ok && o.IsField() {
								assign(o, n.Rhs[i])
							}
						}
					}
				}
			}
			return true
		})
	}
}

func (a *analyzer) resolveVariants() {
	for i := 0; i < 4; i++ {
		for dst, srcs := range a.fieldFlow {
			for _, s := range srcs {
				for v := range a.variants[s] {
					if a.variants[dst] == nil {
						a.variants[dst] = map[string]bool{}
					}
					a.variants[dst][v] = true
				}
			}
		}
	}
}

// structID returns the declaration id of a module struct behind pointers.
func (a *analyzer) structID(t types.Type) string {
	id, _ := a.payload(t)
	return id
}

func (a *analyzer) payload(t types.Type) (id string, list bool) {
	for t != nil {
		switch x := types.Unalias(t).(type) {
		case *types.Pointer:
			t = x.Elem()
		case *types.Slice:
			t, list = x.Elem(), true
		case *types.Array:
			t, list = x.Elem(), true
		case *types.Named:
			if _, ok := x.Underlying().(*types.Struct); ok {
				return a.ids[x.Obj()], list
			}
			if s, ok := x.Underlying().(*types.Slice); ok {
				t, list = s.Elem(), true
				continue
			}
			return "", false
		default:
			return "", false
		}
	}
	return "", false
}

func (a *analyzer) swagID(id string) string {
	for _, n := range a.named {
		if a.ids[n.Obj()] == id {
			return n.Obj().Pkg().Name() + "." + n.Obj().Name()
		}
	}
	return ""
}

func (a *analyzer) collectTypes() {
	docs := map[string]string{}
	for _, p := range a.modPkgs {
		for _, f := range p.Syntax {
			ast.Inspect(f, func(n ast.Node) bool {
				if fl, ok := n.(*ast.Field); ok {
					c := fl.Comment
					if fl.Doc != nil {
						c = fl.Doc
					}
					if c != nil {
						for _, nm := range fl.Names {
							docs[a.fset.Position(nm.Pos()).String()] = strings.TrimSpace(c.Text())
						}
					}
				}
				return true
			})
		}
	}
	for _, n := range a.named {
		st, ok := n.Underlying().(*types.Struct)
		id := a.ids[n.Obj()]
		if !ok || id == "" {
			continue
		}
		ti := TypeInfo{ID: id, Name: n.Obj().Name(), SwagID: n.Obj().Pkg().Name() + "." + n.Obj().Name(), Fields: a.fields(st, docs, 0)}
		a.res.Types[id] = ti
	}
}

func (a *analyzer) fields(st *types.Struct, docs map[string]string, depth int) []Field {
	out := []Field{}
	for i := 0; i < st.NumFields(); i++ {
		v := st.Field(i)
		tag := reflect.StructTag(st.Tag(i)).Get("json")
		parts := strings.Split(tag, ",")
		if parts[0] == "-" && len(parts) == 1 {
			continue
		}
		if v.Embedded() && parts[0] == "" && depth < 4 {
			t := types.Unalias(v.Type())
			if pt, ok := t.(*types.Pointer); ok {
				t = pt.Elem()
			}
			if es, ok := t.Underlying().(*types.Struct); ok {
				out = append(out, a.fields(es, docs, depth+1)...)
				continue
			}
		}
		if !v.Exported() {
			continue
		}
		f := Field{Name: v.Name(), JSON: v.Name(), Type: types.TypeString(v.Type(), func(p *types.Package) string { return p.Name() })}
		if parts[0] != "" {
			f.JSON = parts[0]
		}
		for _, o := range parts[1:] {
			if o == "omitempty" || o == "omitzero" {
				f.Optional = true
			}
		}
		f.TypeID, f.List = a.payload(v.Type())
		if _, ok := v.Type().Underlying().(*types.Interface); ok {
			f.Any = true
			for id := range a.variants[v] {
				f.Variants = append(f.Variants, id)
			}
			sort.Strings(f.Variants)
		}
		f.Doc = docs[a.fset.Position(v.Pos()).String()]
		out = append(out, f)
	}
	return out
}

var verbs = map[string]string{"GET": "GET", "POST": "POST", "PUT": "PUT", "PATCH": "PATCH", "DELETE": "DELETE", "HEAD": "HEAD", "OPTIONS": "OPTIONS",
	"Get": "GET", "Post": "POST", "Put": "PUT", "Patch": "PATCH", "Delete": "DELETE", "Head": "HEAD", "Options": "OPTIONS",
	"Any": "ANY", "All": "ANY", "HandleFunc": "ANY", "Handle": "ANY", "Handler": "ANY", "HandlerFunc": "ANY", "Method": "ANY", "MethodFunc": "ANY", "Add": "ANY"}

func framework(path string) string {
	switch {
	case path == "net/http":
		return "net/http"
	case strings.Contains(path, "go-chi/chi"):
		return "chi"
	case strings.Contains(path, "gin-gonic/gin"):
		return "gin"
	case strings.Contains(path, "labstack/echo"):
		return "echo"
	case strings.Contains(path, "gorilla/mux"):
		return "gorilla/mux"
	case strings.Contains(path, "gofiber/fiber"):
		return "fiber"
	case strings.Contains(path, "julienschmidt/httprouter"):
		return "httprouter"
	}
	return ""
}

func (a *analyzer) routerKind(p *packages.Package, e ast.Expr) string {
	if id, ok := e.(*ast.Ident); ok {
		if pn, ok := p.TypesInfo.Uses[id].(*types.PkgName); ok {
			if pn.Imported().Path() == "net/http" {
				return "net/http"
			}
			return ""
		}
	}
	return routerType(p.TypesInfo.TypeOf(e), 0)
}

func routerType(t types.Type, depth int) string {
	if t == nil || depth > 3 {
		return ""
	}
	t = types.Unalias(t)
	if pt, ok := t.(*types.Pointer); ok {
		t = types.Unalias(pt.Elem())
	}
	n, ok := t.(*types.Named)
	if !ok || n.Obj().Pkg() == nil {
		return ""
	}
	path := n.Obj().Pkg().Path()
	if path == "net/http" && n.Obj().Name() != "ServeMux" {
		return ""
	}
	if f := framework(path); f != "" {
		if n.Obj().Name() == "Context" || n.Obj().Name() == "Ctx" { // the argument of a handler, not a router
			return ""
		}
		return f
	}
	if ownPkgs[n.Obj().Pkg()] == nil && strings.Contains(strings.SplitN(path, "/", 2)[0], ".") && registersRoutes(n) {
		return unversioned.ReplaceAllString(path, "")[strings.LastIndex(unversioned.ReplaceAllString(path, ""), "/")+1:]
	}
	if st, ok := n.Underlying().(*types.Struct); ok { // wrapper embedding a router
		for i := 0; i < st.NumFields(); i++ {
			if st.Field(i).Embedded() {
				if f := routerType(st.Field(i).Type(), depth+1); f != "" {
					return f
				}
			}
		}
	}
	return ""
}

var (
	ownPkgs     map[*types.Package]*packages.Package
	unversioned = regexp.MustCompile(`/v\d+$`)
)

// registersRoutes recognises the router of a library that is not in the list by its shape: several verbs that take a path and a handler.
func registersRoutes(n *types.Named) bool {
	found := 0
	for _, name := range []string{"GET", "POST", "DELETE", "Get", "Post", "Delete"} {
		m, _, _ := types.LookupFieldOrMethod(types.NewPointer(n), true, n.Obj().Pkg(), name)
		if types.IsInterface(n) {
			m, _, _ = types.LookupFieldOrMethod(n, false, n.Obj().Pkg(), name)
		}
		f, ok := m.(*types.Func)
		if !ok {
			continue
		}
		ps := f.Type().(*types.Signature).Params()
		if ps.Len() < 2 || ps.At(0).Type().String() != "string" {
			continue
		}
		t := ps.At(ps.Len() - 1).Type()
		if s, ok := t.(*types.Slice); ok {
			t = s.Elem()
		}
		if isHandler(t) {
			found++
		}
	}
	return found >= 2
}

func (a *analyzer) str(p *packages.Package, e ast.Expr) (string, bool) {
	if tv, ok := p.TypesInfo.Types[e]; ok && tv.Value != nil && tv.Value.Kind() == constant.String {
		return constant.StringVal(tv.Value), true
	}
	return "", false
}

func (a *analyzer) obj(p *packages.Package, e ast.Expr) types.Object {
	switch e := e.(type) {
	case *ast.Ident:
		if o := p.TypesInfo.Uses[e]; o != nil {
			return o
		}
		return p.TypesInfo.Defs[e]
	case *ast.SelectorExpr:
		return p.TypesInfo.Uses[e.Sel]
	case *ast.ParenExpr:
		return a.obj(p, e.X)
	}
	return nil
}

func addTo(m map[types.Object]map[string]bool, o types.Object, vs []string) {
	if o == nil {
		return
	}
	if m[o] == nil {
		m[o] = map[string]bool{}
	}
	for _, v := range vs {
		if len(m[o]) < 8 && len(v) < 200 {
			m[o][v] = true
		}
	}
}

// unknown stands for a path prefix that could not be followed; a route below it is a suspect, not a fact.
const unknown = "\x00"

func join(ps []string, s string) []string {
	out := make([]string, 0, len(ps))
	for _, p := range ps {
		out = append(out, strings.TrimSuffix(p, "/")+s)
	}
	return out
}

func (a *analyzer) prefixes(p *packages.Package, cur *types.Func, e ast.Expr) []string {
	switch x := e.(type) {
	case *ast.ParenExpr:
		return a.prefixes(p, cur, x.X)
	case *ast.CallExpr:
		if s, ok := x.Fun.(*ast.SelectorExpr); ok && a.routerKind(p, s.X) != "" {
			base := a.prefixes(p, cur, s.X)
			if (s.Sel.Name == "Group" || s.Sel.Name == "PathPrefix" || s.Sel.Name == "Route") && len(x.Args) > 0 {
				vs := a.texts(p, cur, x, x.Args[0])
				if t := p.TypesInfo.TypeOf(x.Args[0]); len(vs) == 0 && t != nil && types.AssignableTo(t, types.Typ[types.String]) {
					vs = []string{unknown}
				}
				var out []string
				for _, v := range vs {
					out = append(out, join(base, v)...)
				}
				if len(out) > 0 {
					return out
				}
			}
			return base
		}
	case *ast.Ident, *ast.SelectorExpr:
		if o := a.obj(p, e); o != nil {
			if m := a.prefix[o]; len(m) > 0 {
				out := make([]string, 0, len(m))
				for k := range m {
					out = append(out, k)
				}
				sort.Strings(out)
				return out
			}
		}
	}
	if cur != nil {
		if m := a.fnPrefix[cur]; len(m) > 0 {
			out := []string{}
			for k := range m {
				out = append(out, k)
			}
			sort.Strings(out)
			return out
		}
	}
	return []string{""}
}

func (a *analyzer) routes(p *packages.Package) {
	for _, f := range p.Syntax {
		for _, d := range f.Decls {
			fd, ok := d.(*ast.FuncDecl)
			if !ok || fd.Body == nil {
				continue
			}
			cur, _ := p.TypesInfo.Defs[fd.Name].(*types.Func)
			var stmt ast.Stmt
			ast.Inspect(fd.Body, func(n ast.Node) bool {
				if s, ok := n.(*ast.ExprStmt); ok {
					stmt = s
				}
				switch n := n.(type) {
				case *ast.AssignStmt:
					if len(n.Lhs) == len(n.Rhs) {
						for i := range n.Lhs {
							if routerType(p.TypesInfo.TypeOf(n.Lhs[i]), 0) != "" {
								if _, isCall := n.Rhs[i].(*ast.CallExpr); isCall {
									addTo(a.prefix, a.obj(p, n.Lhs[i]), a.prefixes(p, cur, n.Rhs[i]))
								}
							}
						}
					}
				case *ast.CallExpr:
					a.call(p, cur, n, stmt)
				}
				return true
			})
		}
	}
}

func (a *analyzer) call(p *packages.Package, cur *types.Func, c *ast.CallExpr, stmt ast.Stmt) {
	// Router passed to a module function: propagate its prefix to the parameter.
	if callee := a.callee(p, c); callee != nil {
		if x := a.fns[callee]; x != nil {
			sig := callee.Type().(*types.Signature)
			for i, arg := range c.Args {
				if i < sig.Params().Len() && routerType(p.TypesInfo.TypeOf(arg), 0) != "" {
					addTo(a.prefix, sig.Params().At(i), a.prefixes(p, cur, arg))
				}
			}
		}
	}
	s, ok := c.Fun.(*ast.SelectorExpr)
	if !ok {
		return
	}
	kind := a.routerKind(p, s.X)
	if kind == "" {
		return
	}
	name := s.Sel.Name
	base := a.prefixes(p, cur, s.X)
	// chi style: r.Route("/p", func(r chi.Router) {...}), r.Group(func(r chi.Router) {...}), r.Mount("/p", sub())
	for i, arg := range c.Args {
		if lit, ok := arg.(*ast.FuncLit); ok && len(lit.Type.Params.List) == 1 && len(lit.Type.Params.List[0].Names) == 1 {
			po := p.TypesInfo.Defs[lit.Type.Params.List[0].Names[0]]
			if po != nil && routerType(po.Type(), 0) != "" {
				pre := base
				if i == 1 {
					vs := a.texts(p, cur, c, c.Args[0])
					if len(vs) == 0 {
						vs = []string{unknown}
					}
					pre = nil
					for _, v := range vs {
						pre = append(pre, join(base, v)...)
					}
				}
				addTo(a.prefix, po, pre)
				return
			}
		}
	}
	if name == "Mount" && len(c.Args) == 2 {
		if v, ok := a.str(p, c.Args[0]); ok {
			pre := join(base, strings.TrimSuffix(v, "/"))
			if sub, ok := c.Args[1].(*ast.CallExpr); ok {
				if callee := a.callee(p, sub); callee != nil {
					addTo(a.fnPrefix, callee, pre)
				}
			} else if routerType(p.TypesInfo.TypeOf(c.Args[1]), 0) != "" {
				addTo(a.prefix, a.obj(p, c.Args[1]), pre)
			}
		}
		return
	}
	verb, ok := verbs[name]
	if !ok || len(c.Args) < 2 {
		return
	}
	done := true
	for _, env := range a.loops(p, cur, c, nil) {
		done = a.register(p, cur, c, stmt, kind, verb, context{env: env}) && done
	}
	if done {
		return
	}
	// The path comes from the parameters of a helper: look at its calls.
	if cs := a.callers(p, cur, c, 2); a.usesParams(p, cur, c) && len(cs) > 0 {
		a.wrapped[cur] = true
		for _, x := range cs {
			if !a.register(p, cur, c, stmt, kind, verb, x) {
				a.suspect(x.at.p, x.at.cur, x.at.c, Suspect{Why: "the path is built while the program runs", Sure: true})
			}
		}
		return
	}
	a.suspect(p, cur, c, Suspect{Why: "the path is built while the program runs", Sure: true})
}

// register adds the routes of one call in one context; false means that the path could not be followed.
func (a *analyzer) register(p *packages.Package, cur *types.Func, c *ast.CallExpr, stmt ast.Stmt, kind, verb string, x context) bool {
	args := c.Args
	first, ok := a.text(value{p, cur, args[0], x.env}, 0)
	if !ok {
		return !isFuncLike(p.TypesInfo.TypeOf(args[len(args)-1])) && !isFuncLike(p.TypesInfo.TypeOf(args[1])) // not a registration at all
	}
	if v, isVerb := verbs[first]; isVerb && v == first && len(args) >= 3 { // gin Handle, chi Method, httprouter Handler
		verb = first
		args = args[1:]
		if first, ok = a.text(value{p, cur, args[0], x.env}, 0); !ok {
			return false
		}
	}
	raw := first
	if kind == "net/http" {
		if i := strings.IndexByte(first, ' '); i > 0 {
			verb, first = first[:i], strings.TrimSpace(first[i+1:])
		}
		if !strings.HasPrefix(first, "/") { // host-qualified pattern
			if i := strings.IndexByte(first, '/'); i > 0 {
				first = first[i:]
			}
		}
	}
	if first != "" && !strings.HasPrefix(first, "/") {
		return true
	}
	harg := args[len(args)-1]
	if kind == "echo" || kind == "gorilla/mux" {
		harg = args[1]
	}
	a.cands, a.unproven = nil, false
	hid, lit := a.handlerOf(value{p, cur, harg, x.env})
	cands, unproven := a.cands, a.unproven
	router := value{p: p, cur: cur, e: c.Fun.(*ast.SelectorExpr).X}
	at := c
	if x.at != nil { // a helper: the route belongs to the place that calls it
		if id, ok := router.e.(*ast.Ident); ok {
			if b, ok := x.env[a.obj(p, id)]; ok {
				router = b
			}
		}
		if hp := a.handlerPos; !lit || !hp.IsValid() || hp < c.Pos() || hp > c.End() {
			p, cur, at, stmt = x.at.p, x.at.cur, x.at.c, x.at.stmt
		}
	}
	base := a.prefixes(router.p, router.cur, router.e)
	file, pos := a.rel(at.Pos())
	start := pos.Offset
	if stmt != nil && stmt.Pos() <= at.Pos() && at.End() <= stmt.End() {
		_, sp := a.rel(stmt.Pos())
		start = sp.Offset
	}
	methods := []string{verb}
	if kind == "gorilla/mux" {
		if ms := a.gorillaMethods(p, stmt, at); len(ms) > 0 {
			methods = ms
		}
	}
	in := ""
	if cur != nil {
		in = a.ids[cur]
	}
	for _, b := range base {
		if strings.Contains(b, unknown) {
			a.suspect(p, cur, at, Suspect{Why: "the prefix of its route group is built while the program runs", Sure: true})
			continue
		}
		full := strings.TrimSuffix(b, "/") + first
		if full == "" {
			full = "/"
		}
		for _, m := range methods {
			a.res.Routes = append(a.res.Routes, Route{Method: m, Path: normPath(full), Raw: raw, Handler: hid, Literal: lit, File: file, Line: pos.Line, StmtStart: start, InFunc: in, Framework: kind})
			if hid == "" && (len(cands) > 0 || unproven) {
				a.suspect(p, cur, at, Suspect{Why: "its handler is not certain", Sure: true, Route: m + " " + normPath(full), Candidates: cands})
			}
		}
	}
	return true
}

func (a *analyzer) gorillaMethods(p *packages.Package, stmt ast.Stmt, c *ast.CallExpr) (out []string) {
	if stmt == nil {
		return
	}
	ast.Inspect(stmt, func(n ast.Node) bool {
		if m, ok := n.(*ast.CallExpr); ok {
			if s, ok := m.Fun.(*ast.SelectorExpr); ok && s.Sel.Name == "Methods" && s.X.Pos() <= c.Pos() && c.End() <= s.X.End() {
				for _, x := range m.Args {
					if v, ok := a.str(p, x); ok && v != "OPTIONS" {
						out = append(out, v)
					}
				}
			}
		}
		return true
	})
	return
}

var (
	reColon = regexp.MustCompile(`:([A-Za-z_]\w*)`)
	reStar  = regexp.MustCompile(`\*([A-Za-z_]\w*)`)
	reRegex = regexp.MustCompile(`\{([A-Za-z_]\w*)(?::[^/]*|\.\.\.)\}`)
)

func normPath(s string) string {
	s = strings.ReplaceAll(s, "{$}", "")
	s = reRegex.ReplaceAllString(s, "{$1}")
	if !strings.Contains(s, "{") {
		s = reColon.ReplaceAllString(s, "{$1}")
		s = reStar.ReplaceAllString(s, "{$1}")
	}
	if s == "" {
		s = "/"
	}
	return s
}

func (a *analyzer) dedupeRoutes() {
	seen := map[string]bool{}
	out := []Route{}
	for _, r := range a.res.Routes {
		k := r.Method + " " + r.Path
		if !seen[k] {
			seen[k] = true
			out = append(out, r)
		}
	}
	a.res.Routes = out
}

func (a *analyzer) callee(p *packages.Package, c *ast.CallExpr) *types.Func {
	f := c.Fun
	if ix, ok := f.(*ast.IndexExpr); ok {
		f = ix.X
	}
	o, _ := a.obj(p, f).(*types.Func)
	if o == nil {
		return nil
	}
	return a.concrete(o.Origin())
}

// concrete maps an interface method to its only module implementation.
func (a *analyzer) concrete(f *types.Func) *types.Func {
	if a.fns[f] != nil {
		return f
	}
	sig, ok := f.Type().(*types.Signature)
	if !ok || sig.Recv() == nil {
		return f
	}
	iface, ok := sig.Recv().Type().Underlying().(*types.Interface)
	if !ok || iface.NumMethods() == 0 {
		return f
	}
	var found *types.Func
	for _, n := range a.named {
		if types.IsInterface(n) || n.TypeParams().Len() > 0 {
			continue
		}
		if types.Implements(types.NewPointer(n), iface) {
			if m, _, _ := types.LookupFieldOrMethod(types.NewPointer(n), true, f.Pkg(), f.Name()); m != nil {
				if mf, ok := m.(*types.Func); ok && a.fns[mf] != nil {
					if found != nil && found != mf {
						return f
					}
					found = mf
				}
			}
		}
	}
	if found != nil {
		return found
	}
	return f
}

func (a *analyzer) handlerOf(v value) (string, bool) {
	p, cur := v.p, v.cur
	with := func(e ast.Expr) value { return value{p, cur, e, v.env} }
	switch x := v.e.(type) {
	case *ast.ParenExpr:
		return a.handlerOf(with(x.X))
	case *ast.UnaryExpr:
		if x.Op == token.AND {
			break
		}
	case *ast.FuncLit:
		a.handlerPos = x.Pos()
		if a.litIDs[x] == "" {
			in := a.ids[cur]
			if fn := a.fns[cur]; cur == nil || fn == nil || x.Pos() < fn.body.Pos() || x.End() > fn.body.End() {
				in = a.around(x)
			}
			a.litCount[in]++
			id := fmt.Sprintf("%s$%d", in, a.litCount[in])
			a.litIDs[x], a.lits[id] = id, &fn{id: id, body: x.Body, typ: x.Type, pkg: p}
		}
		return a.litIDs[x], true
	case *ast.CallExpr:
		for i := len(x.Args) - 1; i >= 0; i-- {
			if isFuncLike(p.TypesInfo.TypeOf(x.Args[i])) {
				if id, lit := a.handlerOf(with(x.Args[i])); id != "" || len(a.cands) > 0 {
					return id, lit
				}
			}
		}
		if f := a.callee(p, x); f != nil && a.fns[f] != nil {
			return a.ids[f], false
		}
		if s, ok := x.Fun.(*ast.SelectorExpr); ok && types.IsInterface(typeOr(p.TypesInfo.TypeOf(s.X))) {
			if f := a.method(v, s.X, s.Sel.Name); f != nil {
				return a.ids[f], false
			}
		}
		return "", false
	case *ast.Ident, *ast.SelectorExpr:
		if f, ok := a.obj(p, v.e).(*types.Func); ok {
			f = a.concrete(f.Origin())
			if a.fns[f] != nil {
				return a.ids[f], false
			}
			if s, ok := v.e.(*ast.SelectorExpr); ok && types.IsInterface(typeOr(p.TypesInfo.TypeOf(s.X))) {
				if f := a.method(v, s.X, s.Sel.Name); f != nil {
					return a.ids[f], false
				}
			}
			return "", false
		}
		if b := a.follow(v, false, 0); b.e != v.e {
			return a.handlerOf(b)
		}
		if o := a.obj(p, v.e); o != nil && a.modPkgs[o.Pkg()] != nil {
			a.unproven = true
		}
	}
	if t := p.TypesInfo.TypeOf(v.e); t != nil {
		if m, _, _ := types.LookupFieldOrMethod(t, true, nil, "ServeHTTP"); m != nil {
			if f, ok := m.(*types.Func); ok && a.fns[f] != nil {
				return a.ids[f], false
			}
			if types.IsInterface(t) {
				if f := a.method(v, v.e, "ServeHTTP"); f != nil {
					return a.ids[f], false
				}
			}
		}
	}
	return "", false
}

func typeOr(t types.Type) types.Type {
	if t == nil {
		return types.Typ[types.Invalid]
	}
	return t
}

// around is the declaration that contains a node.
func (a *analyzer) around(n ast.Node) string {
	file, pos := a.rel(n.Pos())
	for _, d := range a.res.Decls {
		if d.File == file && d.Start <= pos.Offset && pos.Offset < d.End {
			return d.ID
		}
	}
	return ""
}

func isFuncLike(t types.Type) bool {
	if t == nil {
		return false
	}
	if _, ok := t.Underlying().(*types.Signature); ok {
		return true
	}
	m, _, _ := types.LookupFieldOrMethod(t, true, nil, "ServeHTTP")
	return m != nil
}

func isHTTPType(t types.Type) bool {
	s := types.TypeString(t, nil)
	for _, k := range []string{"net/http.ResponseWriter", "net/http.Request", "net/url.Values", "gin.Context", "echo/v4.Context", "echo/v5.Context", "echo.Context", "fiber/v2.Ctx", "fiber/v3.Ctx"} {
		if strings.HasSuffix(strings.TrimPrefix(s, "*"), k) {
			return true
		}
	}
	return false
}

var paramCalls = map[string]string{"PathValue": "path", "URLParam": "path", "Param": "path", "Params": "path", "ByName": "path", "URLParamFromCtx": "path",
	"Query": "query", "DefaultQuery": "query", "QueryParam": "query", "GetQuery": "query", "QueryArray": "query", "QueryInt": "query",
	"FormValue": "form", "PostFormValue": "form", "PostForm": "form", "DefaultPostForm": "form", "FormFile": "form", "GetHeader": "header"}

func (a *analyzer) handler(id string) *Handler {
	h := &Handler{Params: []Param{}, Responses: []Response{}, Reach: []string{}}
	start := a.byID[id]
	if start == nil {
		start = a.lits[id]
	}
	if start == nil {
		return h
	}
	seen := map[string]bool{}
	var walk func(x *fn, depth int)
	walk = func(x *fn, depth int) {
		if seen[x.id] {
			return
		}
		seen[x.id] = true
		h.Reach = append(h.Reach, x.id)
		a.inspectHandler(h, x)
		if depth == 0 {
			return
		}
		ast.Inspect(x.body, func(n ast.Node) bool {
			if c, ok := n.(*ast.CallExpr); ok {
				if f := a.callee(x.pkg, c); f != nil && a.fns[f] != nil {
					sig := f.Type().(*types.Signature)
					for i := 0; i < sig.Params().Len(); i++ {
						if isHTTPType(sig.Params().At(i).Type()) {
							walk(a.fns[f], depth-1)
							break
						}
					}
				}
			}
			return true
		})
	}
	walk(start, 3)
	for i := range h.Responses {
		h.Responses[i].SwagID = a.swagID(h.Responses[i].TypeID)
	}
	h.BodySwag = a.swagID(h.BodyType)
	return h
}

func (h *Handler) addParam(p Param) {
	for i, q := range h.Params {
		if q.Name == p.Name && q.In == p.In {
			if q.Default == nil {
				h.Params[i].Default = p.Default
			}
			return
		}
	}
	h.Params = append(h.Params, p)
}

func (h *Handler) addResponse(r Response) {
	for _, q := range h.Responses {
		if q.Status == r.Status && q.TypeID == r.TypeID && strings.Join(q.Strings, "|") == strings.Join(r.Strings, "|") && strings.Join(q.Keys, "|") == strings.Join(r.Keys, "|") {
			return
		}
	}
	h.Responses = append(h.Responses, r)
}

func (a *analyzer) inspectHandler(h *Handler, x *fn) {
	p := x.pkg
	ast.Inspect(x.body, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.IndexExpr: // mux.Vars(r)["id"], vars["id"], query["tag"]
			t := types.TypeString(p.TypesInfo.TypeOf(n.X), nil)
			key, ok := a.str(p, n.Index)
			if !ok {
				return true
			}
			if t == "net/url.Values" {
				h.addParam(Param{Name: key, In: "query", Source: x.id})
			} else if t == "map[string]string" && a.fromVars(p, x, n.X) {
				h.addParam(Param{Name: key, In: "path", Source: x.id})
			}
		case *ast.BinaryExpr, *ast.CaseClause:
			a.methods(p, h, n)
		case *ast.CallExpr:
			a.inspectCall(h, x, n)
		}
		return true
	})
}

func (a *analyzer) methods(p *packages.Package, h *Handler, n ast.Node) {
	var exprs []ast.Expr
	switch n := n.(type) {
	case *ast.BinaryExpr:
		if s, ok := n.X.(*ast.SelectorExpr); ok && s.Sel.Name == "Method" {
			exprs = []ast.Expr{n.Y}
		}
	case *ast.CaseClause:
		exprs = n.List
	}
	for _, e := range exprs {
		if v, ok := a.str(p, e); ok && verbs[v] == v && v != "" && v != "ANY" {
			dup := false
			for _, m := range h.Methods {
				dup = dup || m == v
			}
			if !dup {
				h.Methods = append(h.Methods, v)
			}
		}
	}
}

func (a *analyzer) fromVars(p *packages.Package, x *fn, e ast.Expr) bool {
	if c, ok := e.(*ast.CallExpr); ok {
		if s, ok := c.Fun.(*ast.SelectorExpr); ok {
			return s.Sel.Name == "Vars"
		}
	}
	o := a.obj(p, e)
	found := false
	if o != nil {
		ast.Inspect(x.body, func(n ast.Node) bool {
			if as, ok := n.(*ast.AssignStmt); ok && len(as.Lhs) == 1 && len(as.Rhs) == 1 && a.obj(p, as.Lhs[0]) == o {
				if c, ok := as.Rhs[0].(*ast.CallExpr); ok {
					if s, ok := c.Fun.(*ast.SelectorExpr); ok && s.Sel.Name == "Vars" {
						found = true
					}
				}
			}
			return true
		})
	}
	return found
}

func (a *analyzer) inspectCall(h *Handler, x *fn, c *ast.CallExpr) {
	p := x.pkg
	name, recvT := "", ""
	var recv ast.Expr
	if s, ok := c.Fun.(*ast.SelectorExpr); ok {
		name, recv = s.Sel.Name, s.X
		if t := p.TypesInfo.TypeOf(s.X); t != nil {
			recvT = types.TypeString(t, nil)
		}
	} else if id, ok := c.Fun.(*ast.Ident); ok {
		name = id.Name
	}
	httpRecv := recvT != "" && (isHTTPType(p.TypesInfo.TypeOf(recv)) || strings.Contains(recvT, "httprouter.Params"))
	isChi := false
	if id, ok := recv.(*ast.Ident); ok {
		if pn, ok := p.TypesInfo.Uses[id].(*types.PkgName); ok {
			isChi = framework(pn.Imported().Path()) == "chi"
		}
	}
	// Inputs.
	if in, ok := paramCalls[name]; ok && (httpRecv || isChi) && len(c.Args) > 0 {
		i := 0
		if name == "URLParam" {
			i = 1
		}
		if i < len(c.Args) {
			if key, ok := a.str(p, c.Args[i]); ok {
				pr := Param{Name: key, In: in, Source: x.id}
				if strings.HasPrefix(name, "Default") && len(c.Args) > 1 {
					if d, ok := a.str(p, c.Args[1]); ok {
						pr.Default = &d
					}
				}
				h.addParam(pr)
			}
		}
	}
	if (name == "Get" || name == "Has") && recvT == "net/url.Values" && len(c.Args) == 1 {
		if key, ok := a.str(p, c.Args[0]); ok {
			h.addParam(Param{Name: key, In: "query", Source: x.id})
		}
	}
	if name == "Get" && recvT == "net/http.Header" && len(c.Args) == 1 {
		if s, ok := recv.(*ast.SelectorExpr); ok && s.Sel.Name == "Header" && isHTTPType(p.TypesInfo.TypeOf(s.X)) {
			if key, ok := a.str(p, c.Args[0]); ok {
				h.addParam(Param{Name: key, In: "header", Source: x.id})
			}
		}
	}
	// Module helper reading a named input: queryInt(r, "page", 1).
	if f := a.callee(p, c); f != nil && a.fns[f] != nil {
		a.helperInput(h, x, c, f)
	}
	// Request bodies.
	switch name {
	case "Decode", "Bind", "BindJSON", "ShouldBind", "ShouldBindJSON", "BodyParser", "DecodeJSON", "MustBindWith", "ShouldBindWith":
		for _, arg := range c.Args {
			if id := a.structID(p.TypesInfo.TypeOf(arg)); id != "" && h.BodyType == "" {
				h.BodyType = id
			}
		}
	}
	a.response(h, x, c, name, recvT)
}

func (a *analyzer) helperInput(h *Handler, x *fn, c *ast.CallExpr, f *types.Func) {
	y := a.fns[f]
	sig := f.Type().(*types.Signature)
	for i, arg := range c.Args {
		key, ok := a.str(x.pkg, arg)
		if !ok || i >= sig.Params().Len() {
			continue
		}
		po := sig.Params().At(i)
		in := ""
		ast.Inspect(y.body, func(n ast.Node) bool {
			if cc, ok := n.(*ast.CallExpr); ok {
				for _, ar := range cc.Args {
					if a.obj(y.pkg, ar) == types.Object(po) {
						if s, ok := cc.Fun.(*ast.SelectorExpr); ok {
							rt := types.TypeString(y.pkg.TypesInfo.TypeOf(s.X), nil)
							if s.Sel.Name == "Get" && rt == "net/url.Values" {
								in = "query"
							} else if v, ok := paramCalls[s.Sel.Name]; ok {
								in = v
							}
						}
					}
				}
			}
			return true
		})
		if in == "" {
			continue
		}
		pr := Param{Name: key, In: in, Source: x.id}
		for j, o := range c.Args {
			if j != i {
				if tv, ok := x.pkg.TypesInfo.Types[o]; ok && tv.Value != nil {
					d := tv.Value.ExactString()
					if tv.Value.Kind() == constant.String {
						d = constant.StringVal(tv.Value)
					}
					pr.Default = &d
				}
			}
		}
		h.addParam(pr)
	}
}

var responders = regexp.MustCompile(`(?i)json|xml|error|status|header|write|render|respond|reply|string|content|redirect|send|fail|abort|html|data|problem`)

func (a *analyzer) response(h *Handler, x *fn, c *ast.CallExpr, name, recvT string) {
	p := x.pkg
	status := 0
	for _, arg := range c.Args {
		if tv, ok := p.TypesInfo.Types[arg]; ok && tv.Value != nil && tv.Value.Kind() == constant.Int {
			if v, ok := constant.Int64Val(tv.Value); ok && v >= 100 && v <= 599 && (mentionsStatus(arg) || (responders.MatchString(name) && isHTTPRecv(recvT))) {
				status = int(v)
			}
		}
	}
	if status == 0 {
		if name == "Encode" && strings.Contains(recvT, "json.Encoder") && len(c.Args) == 1 {
			if id, list := a.payload(p.TypesInfo.TypeOf(c.Args[0])); id != "" {
				if !hasStatus(h, id) {
					h.addResponse(Response{Status: 200, TypeID: id, List: list, Source: x.id})
				}
			}
		}
		return
	}
	if !responders.MatchString(name) {
		return
	}
	r := Response{Status: status, Source: x.id}
	for _, arg := range c.Args {
		if s, ok := a.str(p, arg); ok {
			r.Strings = append(r.Strings, s)
			continue
		}
		if id, list := a.payload(p.TypesInfo.TypeOf(arg)); id != "" && r.TypeID == "" {
			r.TypeID, r.List = id, list
		}
		if lit, ok := arg.(*ast.CompositeLit); ok {
			if _, isMap := p.TypesInfo.TypeOf(lit).Underlying().(*types.Map); isMap {
				for _, el := range lit.Elts {
					if kv, ok := el.(*ast.KeyValueExpr); ok {
						if k, ok := a.str(p, kv.Key); ok {
							r.Keys = append(r.Keys, k)
						}
					}
				}
			}
		}
	}
	if f := a.callee(p, c); f != nil {
		if y := a.fns[f]; y != nil && r.TypeID == "" {
			r.TypeID, r.List = a.calleePayload(y, 3)
		}
		if f.FullName() == "net/http.Error" {
			r.Plain = true
		}
	}
	if name == "WriteHeader" && len(h.Responses) > 0 { // a bare status adds nothing when the same status has a payload
		for _, q := range h.Responses {
			if q.Status == status {
				return
			}
		}
	}
	h.addResponse(r)
}

func hasStatus(h *Handler, id string) bool {
	for _, r := range h.Responses {
		if r.TypeID == id {
			return true
		}
	}
	return false
}

func isHTTPRecv(t string) bool {
	return strings.Contains(t, "Context") || strings.Contains(t, "ResponseWriter") || strings.Contains(t, "Ctx")
}

func mentionsStatus(e ast.Expr) bool {
	switch e := e.(type) {
	case *ast.SelectorExpr:
		return strings.HasPrefix(e.Sel.Name, "Status")
	case *ast.Ident:
		return strings.HasPrefix(e.Name, "Status")
	}
	return false
}

func (a *analyzer) calleePayload(y *fn, depth int) (id string, list bool) {
	ast.Inspect(y.body, func(n ast.Node) bool {
		if id != "" {
			return false
		}
		if c, ok := n.(*ast.CallExpr); ok {
			for _, arg := range c.Args {
				if v, l := a.payload(y.pkg.TypesInfo.TypeOf(arg)); v != "" && !isHTTPType(y.pkg.TypesInfo.TypeOf(arg)) {
					id, list = v, l
					return false
				}
			}
			if depth > 0 {
				if f := a.callee(y.pkg, c); f != nil && a.fns[f] != nil && a.fns[f] != y {
					if sig := f.Type().(*types.Signature); sig.Params().Len() > 0 && isHTTPType(sig.Params().At(0).Type()) {
						id, list = a.calleePayload(a.fns[f], depth-1)
					}
				}
			}
		}
		return true
	})
	return
}

func (a *analyzer) env(pkgs []*packages.Package) {
	wrappers := map[types.Object]int{}
	isEnv := func(f *types.Func) bool {
		if f == nil || f.Pkg() == nil {
			return false
		}
		n := f.FullName()
		return n == "os.Getenv" || n == "os.LookupEnv" || n == "syscall.Getenv"
	}
	for round := 0; round < 3; round++ {
		for o, x := range a.fns {
			sig := o.Type().(*types.Signature)
			ast.Inspect(x.body, func(n ast.Node) bool {
				if c, ok := n.(*ast.CallExpr); ok {
					f := a.callee(x.pkg, c)
					idx := 0
					if !isEnv(f) {
						w, ok := wrappers[f]
						if f == nil || !ok {
							return true
						}
						idx = w
					}
					if idx < len(c.Args) {
						ao := a.obj(x.pkg, c.Args[idx])
						for i := 0; i < sig.Params().Len(); i++ {
							if ao != nil && ao == types.Object(sig.Params().At(i)) {
								wrappers[o] = i
							}
						}
					}
				}
				return true
			})
		}
	}
	seen := map[string]bool{}
	add := func(e Env) {
		if !seen[e.Name] && e.Name != "" {
			seen[e.Name] = true
			a.res.Env = append(a.res.Env, e)
		}
	}
	for o, x := range a.fns {
		ast.Inspect(x.body, func(n ast.Node) bool {
			c, ok := n.(*ast.CallExpr)
			if !ok {
				return true
			}
			f := a.callee(x.pkg, c)
			idx, wrapped := 0, false
			if !isEnv(f) {
				if f == nil {
					return true
				}
				if idx, wrapped = wrappers[f]; !wrapped {
					return true
				}
			}
			if idx < len(c.Args) {
				if v, ok := a.str(x.pkg, c.Args[idx]); ok {
					e := Env{Name: v, Source: a.ids[o]}
					if wrapped && idx+1 < len(c.Args) {
						if tv, ok := x.pkg.TypesInfo.Types[c.Args[idx+1]]; ok && tv.Value != nil {
							d := tv.Value.ExactString()
							if tv.Value.Kind() == constant.String {
								d, _ = strconv.Unquote(d)
								d = constant.StringVal(tv.Value)
							}
							e.Default = &d
						}
					}
					add(e)
				}
			}
			return true
		})
	}
	for _, n := range a.named { // `env:"NAME" envDefault:"x"` style configuration structs
		if st, ok := n.Underlying().(*types.Struct); ok {
			for i := 0; i < st.NumFields(); i++ {
				tag := reflect.StructTag(st.Tag(i))
				for _, k := range []string{"env", "envconfig"} {
					if v := strings.Split(tag.Get(k), ",")[0]; v != "" && v == strings.ToUpper(v) {
						e := Env{Name: v, Source: a.ids[n.Obj()]}
						for _, dk := range []string{"envDefault", "default", "env-default"} {
							if d, ok := tag.Lookup(dk); ok {
								e.Default = &d
							}
						}
						add(e)
					}
				}
			}
		}
	}
	sort.Slice(a.res.Env, func(i, j int) bool { return a.res.Env[i].Name < a.res.Env[j].Name })
}
