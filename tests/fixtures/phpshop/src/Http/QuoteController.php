<?php

declare(strict_types=1);

namespace Shop\Http;

use Shop\Domain\Price;

final class QuoteController
{
    public function show(): void
    {
        header('Content-Type: application/json');
        $qty = (int) ($_GET['qty'] ?? 1);
        try {
            echo json_encode(['qty' => $qty, 'cents' => Price::total(250, $qty)]);
        } catch (\InvalidArgumentException $e) {
            http_response_code(422);
            echo json_encode(['error' => 'invalid_qty']);
        }
    }
}
