// Command goscan extracts deterministic facts from a Go module as JSON.
//
//	goscan scan <module dir>      declarations, routes, inputs, responses, env reads
//	goscan fp <file>...           comment-insensitive token fingerprint per file
package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"go/scanner"
	"go/token"
	"os"
)

func main() {
	if len(os.Args) < 3 {
		fmt.Fprintln(os.Stderr, "usage: goscan scan <dir> | goscan fp <file>...")
		os.Exit(2)
	}
	var out any
	var err error
	switch os.Args[1] {
	case "scan":
		out, err = scan(os.Args[2])
	case "fp":
		out, err = fingerprints(os.Args[2:])
	default:
		err = fmt.Errorf("unknown command %q", os.Args[1])
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(out)
}

// fingerprints hashes the token stream, including automatically inserted
// semicolons, so a comment that changes parsing changes the hash.
func fingerprints(files []string) (map[string]string, error) {
	res := map[string]string{}
	for _, f := range files {
		src, err := os.ReadFile(f)
		if err != nil {
			return nil, err
		}
		fset := token.NewFileSet()
		file := fset.AddFile(f, fset.Base(), len(src))
		var s scanner.Scanner
		s.Init(file, src, nil, 0)
		h := sha256.New()
		for {
			_, tok, lit := s.Scan()
			if tok == token.EOF {
				break
			}
			if tok == token.SEMICOLON {
				lit = ""
			}
			fmt.Fprintf(h, "%d:%d:%s\x00", int(tok), len(lit), lit)
		}
		res[f] = hex.EncodeToString(h.Sum(nil))
	}
	return res, nil
}
