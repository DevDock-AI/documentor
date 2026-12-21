<?php
namespace Shop;

/** A router written for this project. */
final class Dispatcher
{
    private array $map = [];
    private string $pattern = '~^/blob/[a-z]+$~';

    public function on(string $verb, string $path, array $handler): void
    {
        $this->map["$verb $path"] = $handler;
    }

    public function run(string $verb, string $uri): void
    {
        [$class, $method] = $this->map["$verb $uri"] ?? [null, null];
        if (!$class && preg_match($this->pattern, $uri)) {
            [$class, $method] = [Items::class, 'show'];
        }
        $class ? (new $class())->$method() : http_response_code(404);
    }
}
