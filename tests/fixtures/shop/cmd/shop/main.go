package main

import (
	"log"
	"net/http"
	"os"

	"example.test/shop/internal/web"
)

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	log.Fatal(http.ListenAndServe(":"+port, web.New()))
}
