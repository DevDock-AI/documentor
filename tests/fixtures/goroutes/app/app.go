package app

import (
	"fmt"
	"net/http"
	"os"
	"regexp"
	"strings"

	"example.com/other/router"
)

type route struct {
	method, path string
	handler      http.HandlerFunc
}

type api struct{ users Users }

// Users has two implementations.
type Users interface {
	List(w http.ResponseWriter, r *http.Request)
}
type SQLUsers struct{}
type FakeUsers struct{}

func (SQLUsers) List(w http.ResponseWriter, r *http.Request)  { w.WriteHeader(200) }
func (FakeUsers) List(w http.ResponseWriter, r *http.Request) { w.WriteHeader(200) }

func NewAPI(u Users) *api { return &api{users: u} }
func Start() http.Handler { return NewAPI(SQLUsers{}).Routes() }

func list(w http.ResponseWriter, r *http.Request) {}
func show(w http.ResponseWriter, r *http.Request) {}

func (a *api) table() []route {
	return []route{
		{"GET", "/table/a", list},
		{method: "POST", path: "/table/b", handler: show},
		{"GET", "/table/c", func(w http.ResponseWriter, r *http.Request) {}},
	}
}

const base = "/base"

func (a *api) Routes() http.Handler {
	mux := http.NewServeMux()
	for _, r := range a.table() {
		mux.HandleFunc(r.method+" "+r.path, r.handler)
	}
	for _, name := range []string{"cats", "dogs"} {
		mux.HandleFunc("GET /animals/"+name, list)
	}
	for p, h := range map[string]http.HandlerFunc{"/map/x": list, "/map/y": show} {
		mux.Handle(p, h)
	}
	mux.HandleFunc(fmt.Sprintf("GET %s/fmt/{id}", base), show)
	get(mux, "/helper", list)
	get(mux, "/helper/{id}", show)
	mux.HandleFunc("GET /users", a.users.List)
	if os.Getenv("ADMIN_PATH") != "" {
		mux.HandleFunc("GET "+os.Getenv("ADMIN_PATH"), list)
	}
	mux.HandleFunc("/hand/", hand)
	mux.HandleFunc("/repo/", repo)
	return mux
}

func get(mux *http.ServeMux, path string, h http.HandlerFunc) {
	mux.HandleFunc("GET /v1"+path, h)
}

func hand(w http.ResponseWriter, r *http.Request) {
	path := r.URL.Path
	switch {
	case path == "/hand/one":
		w.WriteHeader(204)
	case strings.HasPrefix(r.URL.Path, "/hand/two/"):
		w.WriteHeader(200)
	}
}

// Pick cannot be decided by reading the wiring.
func Pick(u Users) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /picked", u.List)
	return mux
}

func Main() {
	if os.Getenv("FAKE") != "" {
		Pick(FakeUsers{})
	} else {
		Pick(SQLUsers{})
	}
	m := router.New()
	m.GET("/lib/a", list)
	g := m.Group("/lib/g")
	g.POST("/b", show)
	m.Register("/lib/any", show)
	for _, v := range []string{"v1", "v2"} {
		m.Group("/"+v).GET("/versioned", list)
	}
}

var blobPath = regexp.MustCompile(`^/(data|keys)/([a-z0-9]*)$`)

// repo cuts the repository name off the path and splits the rest by a pattern.
func repo(w http.ResponseWriter, r *http.Request) {
	parts := strings.SplitN(r.URL.Path, "/", 4)
	if len(parts) < 4 {
		w.WriteHeader(404)
		return
	}
	r.URL.Path = "/" + parts[3]
	blobs(w, r)
}

func blobs(w http.ResponseWriter, r *http.Request) {
	kind := blobKind(r.URL.Path)
	if kind == "" {
		w.WriteHeader(404)
		return
	}
	if r.Method == "HEAD" {
		w.WriteHeader(204)
		return
	}
	w.WriteHeader(200)
}

func blobKind(p string) string {
	m := blobPath.FindStringSubmatch(p)
	if m == nil {
		return ""
	}
	return m[1]
}
