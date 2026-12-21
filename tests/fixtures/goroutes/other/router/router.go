// Package router stands for a routing library that the scanner has never heard of.
package router

import "net/http"

type Mux struct{}

func New() *Mux                                         { return &Mux{} }
func (m *Mux) GET(path string, h http.HandlerFunc)      {}
func (m *Mux) POST(path string, h http.HandlerFunc)     {}
func (m *Mux) Group(prefix string) *Mux                 { return m }
func (m *Mux) Register(path string, h http.HandlerFunc) {}
