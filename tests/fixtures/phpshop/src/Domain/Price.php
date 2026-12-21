<?php

declare(strict_types=1);

namespace Shop\Domain;

final class Price
{
    public const MAX_QTY = 10;

    public static function total(int $cents, int $qty): int
    {
        if ($qty < 1 || $qty > self::MAX_QTY) {
            throw new \InvalidArgumentException('bad quantity');
        }
        return $cents * $qty;
    }
}
