package main

import (
	"log"
	"net/http"
	"os"

	"example.test/routes/app"
)

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	log.Fatal(http.ListenAndServe(":"+port, app.Start()))
}
