<?php

require __DIR__ . '/../src/Controllers.php';
require __DIR__ . '/../src/Dispatcher.php';

use Shop\Dispatcher;
use Shop\Items;
use Shop\Orders;
use Shop\Users;

$web = new Dispatcher();
foreach (require __DIR__ . '/../config/routes.php' as [$verb, $path, $handler]) {
    $web->on($verb, '/v1' . $path, $handler);
}
foreach (['cats', 'dogs'] as $animal) {
    $web->on('GET', "/animals/$animal", [Items::class, 'index']);
}
$web->on('GET', Items::PATH, [Items::class, 'index']);
$web->on('GET', '/users', [Users::class, 'all']);
$web->on('GET', '/orders', [Orders::class, 'all']);
$web->on('GET', getenv('ADMIN_PATH'), [Items::class, 'index']);

$uri = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
if ($uri === '/hand') {
    (new Items())->show();
    return;
}
if (isset($cache)) {
    $cache->get('/not/a/route', fn () => 1);
}
$web->run($_SERVER['REQUEST_METHOD'], $uri);
