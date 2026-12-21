// Package web serves the HTTP API.
package web

import (
	"encoding/json"
	"net/http"
	"strconv"

	"example.test/shop/internal/price"
)

// Quote is the answer of GET /quote/{sku}.
type Quote struct {
	SKU   string `json:"sku"`
	Qty   int    `json:"qty"`
	Cents int64  `json:"cents"`
	Note  string `json:"note,omitempty"`
}

// Problem is the error body.
type Problem struct {
	Code string `json:"code"`
}

func New() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /quote/{sku}", quote)
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		write(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	return mux
}

func quote(w http.ResponseWriter, r *http.Request) {
	qty := 1
	if v := r.URL.Query().Get("qty"); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil {
			write(w, http.StatusBadRequest, Problem{Code: "invalid_qty"})
			return
		}
		qty = n
	}
	total, err := price.Total(250, qty)
	if err != nil {
		write(w, http.StatusBadRequest, Problem{Code: "invalid_qty"})
		return
	}
	write(w, http.StatusOK, Quote{SKU: r.PathValue("sku"), Qty: qty, Cents: total})
}

func write(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}
