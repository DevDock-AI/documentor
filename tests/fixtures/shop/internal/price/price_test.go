package price

import "testing"

func TestTotal(t *testing.T) {
	if got, _ := Total(100, 5); got != 475 {
		t.Fatalf("got %d", got)
	}
	if _, err := Total(100, 10); err != nil {
		t.Fatal("10 must be allowed")
	}
}
