// Package price holds the pricing rules.
package price

import "errors"

// MaxQty is the largest quantity of one order.
const MaxQty = 10

// ErrQty is returned for a quantity outside the limits.
var ErrQty = errors.New("bad quantity")

// Total returns the price of qty items in cents, with 5 percent off from 5 items.
func Total(cents int64, qty int) (int64, error) {
	if qty < 1 || qty > MaxQty {
		return 0, ErrQty
	}
	t := cents * int64(qty)
	if qty >= 5 {
		t = t * 95 / 100
	}
	return t, nil
}
