<?php
namespace Shop;

interface Users { public function all(): void; }
final class SqlUsers implements Users { public function all(): void { http_response_code(200); echo json_encode(['from' => 'sql']); } }
final class FakeUsers implements Users { public function all(): void { echo json_encode(['from' => 'fake']); } }

interface Orders { public function all(): void; }
final class SqlOrders implements Orders { public function all(): void { echo json_encode(['orders' => []]); } }
final class FakeOrders implements Orders { public function all(): void { echo json_encode(['orders' => []]); } }

final class Items
{
    public const PATH = '/items';

    public function index(): void { echo json_encode(['items' => []]); }
    public function show(): void { echo json_encode(['item' => 1]); }
}
