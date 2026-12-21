<?php

return [
    'GET /table/a' => [Shop\Items::class, 'index'],
    '/table/b' => ['POST' => 'Shop\Items@show'],
    ['path' => '/table/c', 'method' => 'DELETE', 'controller' => Shop\Items::class, 'action' => 'show'],
    Shop\Users::class => Shop\SqlUsers::class,
];
