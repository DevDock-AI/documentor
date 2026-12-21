<?php

declare(strict_types=1);

require __DIR__ . '/../src/Domain/Price.php';
require __DIR__ . '/../src/Http/QuoteController.php';

$path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
$method = $_SERVER['REQUEST_METHOD'];

if ($method === 'GET' && $path === '/quote') {
    (new Shop\Http\QuoteController())->show();
    return;
}
http_response_code(404);
echo 'nothing here';
