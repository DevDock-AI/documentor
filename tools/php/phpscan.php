<?php
// phpscan: deterministic facts from a PHP project as JSON. Same output shape as tools/go/goscan.
//   php phpscan.php scan <dir> <file list>   (file list: newline-separated relative paths)
//   php phpscan.php fp <file>...             comment- and whitespace-insensitive token fingerprints
declare(strict_types=1);
error_reporting(E_ALL & ~E_DEPRECATED);
ini_set('memory_limit', '2G');
require __DIR__ . '/vendor/autoload.php';

use PhpParser\Node;
use PhpParser\Node\Expr;
use PhpParser\Node\Scalar;
use PhpParser\Node\Stmt;
use PhpParser\NodeFinder;

if (($argv[1] ?? '') === 'fp') {
    $out = [];
    foreach (array_slice($argv, 2) as $f) {
        $h = hash_init('sha256');
        foreach (token_get_all(file_get_contents($f)) as $t) {
            if (is_array($t)) {
                if (in_array($t[0], [T_COMMENT, T_DOC_COMMENT, T_WHITESPACE], true)) continue;
                $s = $t[0] === T_OPEN_TAG ? '<?php' : $t[1];
                hash_update($h, token_name($t[0]) . ':' . strlen($s) . ':' . $s . "\0");
            } else {
                hash_update($h, $t . "\0");
            }
        }
        $out[$f] = hash_final($h);
    }
    echo json_encode($out), "\n";
    exit(0);
}
if (($argv[1] ?? '') !== 'scan' || $argc < 4) {
    fwrite(STDERR, "usage: phpscan scan <dir> <listfile> | phpscan fp <file>...\n");
    exit(2);
}
echo json_encode((new Scanner($argv[2]))->run(array_filter(explode("\n", file_get_contents($argv[3])))), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE), "\n";

final class Scanner
{
    private const VERBS = ['get' => 'GET', 'post' => 'POST', 'put' => 'PUT', 'patch' => 'PATCH', 'delete' => 'DELETE', 'options' => 'OPTIONS', 'head' => 'HEAD', 'any' => 'ANY'];
    private const ROUTERS = ['app', 'group', 'router', 'route', 'routes', 'r', 'g', 'api', 'klein', 'f3', 'slim'];
    private const EXC = ['HttpNotFoundException' => 404, 'NotFoundHttpException' => 404, 'ModelNotFoundException' => 404, 'HttpBadRequestException' => 400, 'BadRequestHttpException' => 400,
        'HttpUnauthorizedException' => 401, 'UnauthorizedHttpException' => 401, 'AccessDeniedHttpException' => 403, 'HttpForbiddenException' => 403, 'ConflictHttpException' => 409,
        'UnprocessableEntityHttpException' => 422, 'HttpMethodNotAllowedException' => 405];
    private array $res = ['lang' => 'php', 'module' => '', 'errors' => [], 'decls' => [], 'types' => [], 'routes' => [], 'handlers' => [], 'env' => [], 'mains' => [], 'suspects' => []];
    private array $asts = [];
    private array $classes = [];   // fqcn => [id, node, file]
    private array $bodies = [];    // id => [node, fqcn|null, file]
    private array $functions = [];
    private NodeFinder $find;
    private array $laravelPrefix = [];
    private array $env = [];       // loop variable => the list element it stands for
    private array $once = [];      // scope => variable => its only value
    private array $bound = [];     // interface or abstract class => the class a container or a route gets for it
    private array $used = [];      // methods whose calls registered routes: routers written in the project
    private array $used_lists = []; // lists that a loop already went over
    private array $cands = [];
    private string $file = '';

    public function __construct(private string $root) { $this->find = new NodeFinder(); }

    public function run(array $files): array
    {
        $composer = json_decode((string) @file_get_contents("$this->root/composer.json"), true) ?: [];
        $this->res['module'] = $composer['name'] ?? basename($this->root);
        $parser = (new PhpParser\ParserFactory())->createForNewestSupportedVersion();
        foreach ($files as $f) {
            $src = (string) @file_get_contents("$this->root/$f");
            try {
                $ast = $parser->parse($src) ?? [];
            } catch (\PhpParser\Error $e) {
                $this->res['errors'][] = "$f: " . $e->getMessage();
                continue;
            }
            $tr = new PhpParser\NodeTraverser(new PhpParser\NodeVisitor\NameResolver(), new PhpParser\NodeVisitor\ParentConnectingVisitor());
            $this->asts[$f] = $tr->traverse($ast);
            foreach ($this->asts[$f] as $s) $s->setAttribute('file', $f);
        }
        foreach ($this->asts as $f => $ast) $this->collect($f, $ast);
        $this->bindings();
        $this->refs();
        $this->types();
        foreach ($this->asts as $f => $ast) {
            $this->file = $f;
            $this->attributeRoutes($f, $ast);
            $pre = str_starts_with($f, 'routes/api') ? '/api' : '';
            $this->walk($f, $ast, $pre, null);
        }
        foreach ($this->asts as $f => $ast) { $this->file = $f; $this->tables($f, $ast); }
        foreach ($this->asts as $f => $ast) { $this->file = $f; $this->comparisons($f, $ast); }
        $this->res['suspects'] = array_values(array_filter($this->res['suspects'], fn($s) => !$s['wrapper'] || !isset($this->used[$s['wrapper']])));
        $seen = [];
        $this->res['routes'] = array_values(array_filter($this->res['routes'], function ($r) use (&$seen) {
            $k = $r['method'] . ' ' . $r['path'];
            return isset($seen[$k]) ? false : $seen[$k] = true;
        }));
        $methods = [];
        foreach ($this->res['routes'] as $r) $methods[$r['handler']] = $r['method'];
        foreach ($this->bodies as $id => [$node]) {
            if (isset($methods[$id]) || $this->httpLike($node)) $this->res['handlers'][$id] = $this->handler($id, $methods[$id] ?? 'GET');
        }
        $this->env();
        foreach (['public/index.php', 'index.php', 'web/index.php', 'artisan', 'bin/console'] as $m) if (is_file("$this->root/$m")) $this->res['mains'][] = $m;
        foreach (['types', 'handlers'] as $k) $this->res[$k] = (object) $this->res[$k];
        return $this->res;
    }

    private function dir(string $f): string { return dirname($f); }

    private function add(string $f, string $id, string $name, string $recv, string $kind, Node $n, ?Node $nameNode = null, string $sig = '', bool $exported = true, string $value = ''): void
    {
        $doc = $n->getDocComment();
        $this->res['decls'][] = ['id' => $id, 'name' => $name, 'recv' => $recv, 'kind' => $kind, 'pkg' => $this->dir($f), 'pkg_name' => basename($this->dir($f)), 'file' => $f,
            'line' => $n->getStartLine(), 'start' => $n->getStartFilePos(), 'doc_start' => $doc ? $doc->getStartFilePos() : -1, 'doc_end' => $doc ? $doc->getEndFilePos() + 1 : -1,
            'end' => $n->getEndFilePos() + 1, 'signature' => $sig, 'doc' => $doc ? trim(preg_replace('~^\s*/?\*+/?~m', '', $doc->getText())) : '', 'exported' => $exported, 'value' => $value, 'refs' => []];
    }

    private function sig(Node\FunctionLike $m): string
    {
        $pr = new PhpParser\PrettyPrinter\Standard();
        $ps = array_map(fn($p) => trim(($p->type ? $pr->prettyPrint([$p->type]) : '') . ' $' . (is_string($p->var->name ?? null) ? $p->var->name : '?') . ($p->default ? ' = ' . $pr->prettyPrintExpr($p->default) : '')), $m->getParams());
        return '(' . implode(', ', $ps) . ')' . ($m->getReturnType() ? ': ' . $pr->prettyPrint([$m->getReturnType()]) : '');
    }

    private function collect(string $f, array $ast): void
    {
        $dir = $this->dir($f);
        foreach ($this->find->findInstanceOf($ast, Stmt\ClassLike::class) as $c) {
            if (!$c->name) continue;
            $cn = $c->name->toString();
            $id = "$dir#$cn";
            $this->classes[ltrim($c->namespacedName->toString(), '\\')] = [$id, $c, $f];
            $this->add($f, $id, $cn, '', 'type', $c);
            foreach ($c->getMethods() as $m) {
                $mid = "$id." . $m->name;
                $this->bodies[$mid] = [$m, ltrim($c->namespacedName->toString(), '\\'), $f];
                $this->add($f, $mid, $m->name->toString(), $cn, 'method', $m, null, $this->sig($m), $m->isPublic());
            }
            foreach ($c->stmts as $s) if ($s instanceof Stmt\ClassConst) foreach ($s->consts as $k) {
                $v = $this->val($k->value);
                $this->add($f, "$id." . $k->name, $k->name->toString(), $cn, 'const', $s, null, '', $s->isPublic(), is_scalar($v) ? json_encode($v, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE) : '');
            }
            foreach ($c->stmts as $s) if ($s instanceof Stmt\EnumCase) $this->add($f, "$id." . $s->name, $s->name->toString(), $cn, 'const', $s, null, '', true, $s->expr ? (string) json_encode($this->val($s->expr)) : '');
        }
        foreach ($this->find->findInstanceOf($ast, Stmt\Function_::class) as $fn) {
            $id = "$dir#" . $fn->name;
            $this->functions[ltrim($fn->namespacedName->toString(), '\\')] = $id;
            $this->bodies[$id] = [$fn, null, $f];
            $this->add($f, $id, $fn->name->toString(), '', 'func', $fn, null, $this->sig($fn));
        }
        // Files with top-level code (routes, bootstrap, front controllers) are one script declaration.
        $top = array_filter($this->flat($ast), fn($s) => !($s instanceof Stmt\ClassLike || $s instanceof Stmt\Function_ || $s instanceof Stmt\Use_ || $s instanceof Stmt\GroupUse || $s instanceof Stmt\Declare_ || $s instanceof Stmt\Nop || $s instanceof Stmt\InlineHTML));
        if ($top) {
            $id = "$dir#" . basename($f);
            $first = reset($top); $last = end($top);
            $this->add($f, $id, basename($f), '', 'script', $first);
            $k = count($this->res['decls']) - 1;
            $this->res['decls'][$k]['end'] = $last->getEndFilePos() + 1;
            $this->res['decls'][$k]['doc_start'] = -1;
            $this->bodies[$id] = [new Stmt\Block(array_values($top)), null, $f];
        }
    }

    private function flat(array $ast): array
    {
        $o = [];
        foreach ($ast as $s) $o = $s instanceof Stmt\Namespace_ ? array_merge($o, $s->stmts) : array_merge($o, [$s]);
        return $o;
    }

    private function fq(?Node $n): string { return $n instanceof Node\Name ? ltrim($n->toString(), '\\') : ''; }

    private function propType(?string $cls, string $prop): string
    {
        for ($i = 0; $cls && isset($this->classes[$cls]) && $i < 4; $i++) {
            $c = $this->classes[$cls][1];
            foreach ($c->getProperties() as $p) foreach ($p->props as $pp) if ($pp->name->toString() === $prop) return $this->fq($p->type);
            if ($m = $c->getMethod('__construct')) {
                foreach ($m->params as $p) if ($p->var->name === $prop && ($p->flags || true)) return $this->fq($p->type);
            }
            $cls = $c instanceof Stmt\Class_ ? $this->fq($c->extends) : null;
        }
        return '';
    }

    private function methodId(?string $cls, string $m): ?string
    {
        for ($i = 0; $cls && isset($this->classes[$cls]) && $i < 5; $i++) {
            $c = $this->classes[$cls][1];
            if ($c->getMethod($m)) {
                if ($c instanceof Stmt\Interface_) {
                    $impl = array_filter($this->classes, fn($x) => $x[1] instanceof Stmt\Class_ && in_array($cls, array_map(fn($n) => $this->fq($n), $x[1]->implements), true));
                    if (count($impl) === 1) return $this->methodId(array_key_first($impl), $m);
                }
                return $this->classes[$cls][0] . ".$m";
            }
            foreach ($c->getTraitUses() as $tu) foreach ($tu->traits as $t) if ($r = $this->methodId($this->fq($t), $m)) return $r;
            $cls = $c instanceof Stmt\Class_ ? $this->fq($c->extends) : null;
        }
        return null;
    }

    private function target(Node $n, ?string $cls, Node $scope): ?string
    {
        if ($n instanceof Expr\StaticCall && $n->name instanceof Node\Identifier) {
            $c = $this->fq($n->class);
            return $this->methodId(in_array($c, ['self', 'static', 'parent'], true) ? $cls : $c, $n->name->toString());
        }
        if ($n instanceof Expr\FuncCall) return $this->functions[$this->fq($n->name)] ?? null;
        if (($n instanceof Expr\MethodCall || $n instanceof Expr\NullsafeMethodCall) && $n->name instanceof Node\Identifier) {
            $v = $n->var;
            if ($v instanceof Expr\Variable && $v->name === 'this') return $this->methodId($cls, $n->name->toString());
            if ($v instanceof Expr\PropertyFetch && $v->var instanceof Expr\Variable && $v->var->name === 'this' && $v->name instanceof Node\Identifier) return $this->methodId($this->propType($cls, $v->name->toString()), $n->name->toString());
            if ($v instanceof Expr\Variable && $scope instanceof Node\FunctionLike) foreach ($scope->getParams() as $p) if ($p->var->name === $v->name) return $this->methodId($this->fq($p->type), $n->name->toString());
        }
        return null;
    }

    private function refs(): void
    {
        $idx = [];
        foreach ($this->res['decls'] as $i => $d) $idx[$d['id']] = $i;
        $record = function (string $id, $node, ?string $cls) use ($idx) {
            $set = [];
            foreach ($this->find->find([$node], fn() => true) as $n) {
                if ($n instanceof Node\Name) { $c = $this->classes[$this->fq($n)][0] ?? null; if ($c) $set[$c] = 1; }
                if ($t = $this->target($n, $cls, $node)) $set[$t] = 1;
                if ($n instanceof Expr\ClassConstFetch && $n->name instanceof Node\Identifier) {
                    $c = $this->fq($n->class);
                    $c = in_array($c, ['self', 'static'], true) ? $cls : $c;
                    if ($c && isset($this->classes[$c])) { $k = $this->classes[$c][0] . '.' . $n->name; if (isset($idx[$k])) $set[$k] = 1; }
                }
            }
            unset($set[$id]);
            ksort($set);
            $this->res['decls'][$idx[$id]]['refs'] = array_keys($set);
        };
        foreach ($this->bodies as $id => [$n, $cls]) $record($id, $n, $cls);
        foreach ($this->classes as $fq => [$id, $c]) {
            $set = [];
            $bases = array_merge($c instanceof Stmt\Class_ ? [$c->extends] : [], $c->implements ?? [], $c instanceof Stmt\Interface_ ? $c->extends : []);
            foreach ($bases as $b) if ($b && isset($this->classes[$this->fq($b)])) $set[] = $this->classes[$this->fq($b)][0];
            $this->res['decls'][$idx[$id]]['refs'] = $set;
        }
    }

    private function types(): void
    {
        foreach ($this->classes as [$id, $c]) {
            $fields = [];
            $add = function (string $n, ?Node $t, string $doc = '') use (&$fields) {
                $null = $t instanceof Node\NullableType;
                $b = $null ? $t->type : $t;
                $name = $b instanceof Node\Name || $b instanceof Node\Identifier ? ltrim($b->toString(), '\\') : 'mixed';
                $fields[$n] = ['name' => $n, 'json' => $n, 'optional' => false, 'nullable' => $null, 'type' => $name, 'type_id' => $this->classes[$name][0] ?? null, 'list' => $name === 'array', 'doc' => $doc];
            };
            foreach ($c->getProperties() as $p) if (!$p->isStatic()) foreach ($p->props as $pp) $add($pp->name->toString(), $p->type);
            if ($m = $c->getMethod('__construct')) foreach ($m->params as $p) if ($p->flags) $add($p->var->name, $p->type);
            foreach (['jsonSerialize', 'toArray'] as $sm) if ($m = $c->getMethod($sm)) {
                $keys = [];
                foreach ($this->find->findInstanceOf($m->stmts ?? [], Stmt\Return_::class) as $r) $keys = array_merge($keys, $this->keys($r->expr));
                if ($keys) { $old = $fields; $fields = []; foreach (array_unique($keys) as $k) $fields[$k] = ($old[$k] ?? ['name' => $k, 'optional' => false, 'nullable' => false, 'type' => 'mixed', 'type_id' => null, 'list' => false, 'doc' => '']) + ['json' => $k]; break; }
            }
            if ($fields) $this->res['types'][$id] = ['id' => $id, 'name' => $c->name->toString(), 'swag_id' => $c->name->toString(), 'fields' => array_values($fields)];
        }
    }

    private function keys(?Node $e): array
    {
        $o = [];
        if ($e instanceof Expr\Array_) foreach ($e->items as $i) if ($i && $i->key && is_string($k = $this->val($i->key))) $o[] = $k;
        return $o;
    }

    private function val(?Node $e): mixed
    {
        if ($e instanceof Scalar\String_ || $e instanceof Scalar\Int_ || $e instanceof Scalar\Float_) return $e->value;
        if ($e instanceof Expr\ConstFetch) return match (strtolower($e->name->toString())) { 'true' => true, 'false' => false, default => null };
        if ($e instanceof Expr\UnaryMinus && is_numeric($v = $this->val($e->expr))) return -$v;
        if ($e instanceof Expr\BinaryOp\Concat) { $l = $this->val($e->left); $r = $this->val($e->right); return is_string($l) && is_string($r) ? $l . $r : null; }
        if ($e instanceof Expr\ClassConstFetch && $e->name instanceof Node\Identifier) {
            $c = $this->fq($e->class); $n = $e->name->toString();
            if ($n === 'class') return $c;
            if (preg_match('/^HTTP_/', $n) && defined("H_$n")) return constant("H_$n");
            if (isset(self::HTTP[$n])) return self::HTTP[$n];
            if (isset($this->classes[$c])) foreach ($this->classes[$c][1]->getConstants() as $cc) foreach ($cc->consts as $k) if ($k->name->toString() === $n) return $this->val($k->value);
        }
        return null;
    }

    /** Like val(), and also follows loop variables, variables with one value, list elements and text with variables in it. */
    private function text(?Node $e, int $depth = 0): mixed
    {
        if (!$e || $depth > 12) return null;
        if (($v = $this->val($e)) !== null) return $v;
        if ($e instanceof Expr\BinaryOp\Concat) { $l = $this->text($e->left, $depth + 1); $r = $this->text($e->right, $depth + 1); return is_scalar($l) && is_scalar($r) ? $l . $r : null; }
        if ($e instanceof Scalar\InterpolatedString) {
            $o = '';
            foreach ($e->parts as $p) { $s = $p instanceof Node\InterpolatedStringPart ? $p->value : $this->text($p, $depth + 1); if (!is_scalar($s)) return null; $o .= $s; }
            return $o;
        }
        if ($e instanceof Expr\FuncCall && $this->fq($e->name) === 'sprintf' && !$e->isFirstClassCallable()) {
            $a = array_map(fn($x) => $this->text($x->value, $depth + 1), $e->getArgs());
            return in_array(null, $a, true) || substr_count((string) $a[0], '%') !== count($a) - 1 ? null : sprintf(...$a);
        }
        $n = $this->follow($e);
        return $n !== $e ? $this->text($n, $depth + 1) : null;
    }

    /** From a name to the expression that gives it its value, as far as that is certain. */
    private function follow(Node $e, int $depth = 0): Node
    {
        if ($depth > 12) return $e;
        $n = null;
        if ($e instanceof Expr\Variable && is_string($e->name)) $n = $this->env[$e->name] ?? $this->only($e);
        elseif ($e instanceof Expr\ArrayDimFetch && $e->dim) {
            $a = $this->follow($e->var, $depth + 1); $k = $this->text($e->dim, $depth + 1);
            if ($a instanceof Expr\Array_ && $k !== null) foreach ($a->items as $i => $it) if ($it && ($it->key ? $this->text($it->key) : $i) === $k) { $n = $it->value; break; }
        } elseif ($e instanceof Expr\PropertyFetch && $e->var instanceof Expr\Variable && $e->var->name === 'this' && $e->name instanceof Node\Identifier) {
            $c = $this->up($e, Stmt\Class_::class);
            $sets = $c ? $this->find->find($c->stmts, fn($x) => $x instanceof Expr\Assign && ($x->var instanceof Expr\ArrayDimFetch ? $x->var->var : $x->var) instanceof Expr\PropertyFetch && ($x->var instanceof Expr\ArrayDimFetch ? $x->var->var : $x->var)->name == $e->name) : [];
            if ($c && !$sets) foreach ($c->getProperties() as $p) foreach ($p->props as $pp) if ($pp->name->toString() === $e->name->toString()) $n = $pp->default;
            if (count($sets) === 1 && $sets[0]->var instanceof Expr\PropertyFetch) $n = $sets[0]->expr;
        } elseif ($e instanceof Expr\ClassConstFetch && $e->name instanceof Node\Identifier) {
            $c = $this->fq($e->class);
            $node = in_array($c, ['self', 'static'], true) ? $this->up($e, Stmt\ClassLike::class) : ($this->classes[$c][1] ?? null);
            if ($node) foreach ($node->getConstants() as $cc) foreach ($cc->consts as $k) if ($k->name->toString() === $e->name->toString()) $n = $k->value;
        } elseif ($e instanceof Expr\Include_) {
            $p = $e->expr; $tail = '';
            while ($p instanceof Expr\BinaryOp\Concat) { $tail = (is_string($s = $this->val($p->right)) ? $s : '') . $tail; $p = $p->left; }
            $tail = ltrim(preg_replace('~^(/?\.\.?/)+~', '', $tail ?: (string) $this->val($p)), '/');
            $hits = $tail === '' ? [] : array_filter(array_keys($this->asts), fn($f) => $f === $tail || str_ends_with($f, "/$tail"));
            if (count($hits) === 1) foreach ($this->flat($this->asts[reset($hits)]) as $s) if ($s instanceof Stmt\Return_) $n = $s->expr;
        } elseif (($e instanceof Expr\MethodCall || $e instanceof Expr\StaticCall || $e instanceof Expr\FuncCall) && !$e->isFirstClassCallable()) {
            $c = $this->up($e, Stmt\Class_::class);
            $t = $this->target($e, $c && $c->name ? ltrim($c->namespacedName->toString(), '\\') : null, $this->up($e, Node\FunctionLike::class) ?? $e);
            $b = $t ? $this->bodies[$t][0] ?? null : null;
            $rs = $b ? $this->find->findInstanceOf($b->getStmts() ?? [], Stmt\Return_::class) : [];
            if (count($rs) === 1 && $rs[0]->expr instanceof Expr\Array_) $n = $rs[0]->expr;
        }
        return $n ? $this->follow($n, $depth + 1) : $e;
    }

    private function up(Node $n, string $class): ?Node
    {
        while ($n = $n->getAttribute('parent')) if ($n instanceof $class) return $n;
        return null;
    }

    /** The value of a variable that is assigned exactly once in its function or script. */
    private function only(Expr\Variable $v): ?Node
    {
        $scope = $this->up($v, Node\FunctionLike::class);
        while ($scope instanceof Expr\ArrowFunction) $scope = $this->up($scope, Node\FunctionLike::class);
        $key = $scope ? spl_object_id($scope) : $this->file($v);
        if (!isset($this->once[$key])) {
            $all = [];
            $in = $scope ? $scope->getStmts() ?? [] : $this->asts[$key] ?? [];
            foreach ($this->find->find($in, fn($x) => $x instanceof Expr\Assign || $x instanceof Expr\AssignOp || $x instanceof Expr\AssignRef || $x instanceof Stmt\Foreach_) as $a) {
                $inner = $this->up($a, Node\FunctionLike::class);
                while ($inner instanceof Expr\ArrowFunction) $inner = $this->up($inner, Node\FunctionLike::class);
                if ($inner !== $scope) continue;
                $t = $a instanceof Stmt\Foreach_ ? $a->valueVar : $a->var; $direct = $t instanceof Expr\Variable;
                while ($t instanceof Expr\ArrayDimFetch) $t = $t->var;
                if ($t instanceof Expr\Variable && is_string($t->name)) $all[$t->name][] = $direct && $a instanceof Expr\Assign ? $a->expr : null;
            }
            $this->once[$key] = array_map(fn($x) => count($x) === 1 ? $x[0] : null, $all);
        }
        if (isset($this->once[$key][$v->name])) return $this->once[$key][$v->name];
        if ($scope instanceof Expr\Closure) foreach ($scope->uses as $u) if ($u->var->name === $v->name) return $this->env[$v->name] ?? $this->only($this->outside($scope, $v));
        return null;
    }

    private function outside(Node $scope, Expr\Variable $v): Expr\Variable
    {
        $c = new Expr\Variable($v->name, ['parent' => $scope->getAttribute('parent'), 'file' => $this->file($scope)]);
        return $c;
    }

    private function file(Node $n): string
    {
        while (!$n->hasAttribute('file') && ($p = $n->getAttribute('parent'))) $n = $p;
        return $n->getAttribute('file') ?? $this->file;
    }

    /** Which class stands behind an interface: container entries such as bind(I::class, A::class) or I::class => autowire(A::class). */
    private function bindings(): void
    {
        $note = function (?Node $k, ?Node $v): void {
            if (!$k instanceof Expr\ClassConstFetch || !$v) return;
            $i = $this->fq($k->class);
            if (!isset($this->classes[$i])) return;
            foreach ($this->find->find([$v], fn($x) => $x instanceof Expr\ClassConstFetch || $x instanceof Expr\New_) as $x) {
                $c = $x->class instanceof Node\Name ? $this->fq($x->class) : '';
                if ($c !== $i && in_array($i, $this->parents($c), true)) $this->bound[$i][$c] = 1;
            }
        };
        foreach ($this->asts as $ast) {
            foreach ($this->find->findInstanceOf($ast, Node\ArrayItem::class) as $it) $note($it->key, $it->value);
            foreach ($this->find->find($ast, fn($x) => $x instanceof Expr\MethodCall || $x instanceof Expr\StaticCall) as $c) if (!$c->isFirstClassCallable() && count($c->args) >= 2) $note($c->args[0]->value ?? null, $c->args[1]->value ?? null);
        }
    }

    private function parents(string $c): array
    {
        $n = $this->classes[$c][1] ?? null;
        if (!$n) return [];
        $o = array_map(fn($x) => $this->fq($x), array_merge($n instanceof Stmt\Class_ && $n->extends ? [$n->extends] : [], $n->implements ?? [], $n instanceof Stmt\Interface_ ? $n->extends : []));
        foreach ($o as $p) $o = array_merge($o, $this->parents($p));
        return $o;
    }

    private const HTTP = ['HTTP_OK' => 200, 'HTTP_CREATED' => 201, 'HTTP_ACCEPTED' => 202, 'HTTP_NO_CONTENT' => 204, 'HTTP_MOVED_PERMANENTLY' => 301, 'HTTP_FOUND' => 302, 'HTTP_SEE_OTHER' => 303, 'HTTP_BAD_REQUEST' => 400,
        'HTTP_UNAUTHORIZED' => 401, 'HTTP_FORBIDDEN' => 403, 'HTTP_NOT_FOUND' => 404, 'HTTP_METHOD_NOT_ALLOWED' => 405, 'HTTP_CONFLICT' => 409, 'HTTP_GONE' => 410, 'HTTP_UNPROCESSABLE_ENTITY' => 422,
        'HTTP_TOO_MANY_REQUESTS' => 429, 'HTTP_INTERNAL_SERVER_ERROR' => 500, 'HTTP_SERVICE_UNAVAILABLE' => 503];

    private function route(string $f, Node $n, string $m, string $path, ?string $h, string $fw, bool $lit = false): void
    {
        $path = preg_replace(['~\{(\w+)(?::(?:[^{}]|\{[^{}]*\})*|<[^>]*>[^}]*|\?[^}]*)\}~', '~\[([^\]]*)\]~', '~//+~'], ['{$1}', '$1', '/'], '/' . $path);
        $path = rtrim($path, '/') ?: '/';
        $s = $n;
        while (($p = $s->getAttribute('parent')) && !($s instanceof Stmt)) $s = $p;
        $this->res['routes'][] = ['method' => strtoupper($m), 'path' => $path, 'raw' => $path, 'handler' => $h ?? '', 'literal' => $lit, 'file' => $f, 'line' => $n->getStartLine(), 'stmt_start' => $s->getStartFilePos(),
            'in_func' => $this->dir($f) . '#' . basename($f), 'framework' => $fw];
    }

    private function attributeRoutes(string $f, array $ast): void
    {
        foreach ($this->find->findInstanceOf($ast, Stmt\Class_::class) as $c) {
            if (!$c->name) continue;
            $read = function (array $groups): array {
                $o = [];
                foreach ($groups as $g) foreach ($g->attrs as $a) {
                    if (!preg_match('~(^|\\\\)Route$~', $a->name->toString())) continue;
                    $r = ['path' => '', 'methods' => []];
                    foreach ($a->args as $i => $arg) {
                        $k = $arg->name?->toString() ?? ($i === 0 ? 'path' : '');
                        if ($k === 'path' && $arg->value instanceof Expr\Array_) $r['path'] = (string) ($this->val($arg->value->items[0]->value ?? null) ?? '');
                        elseif ($k === 'path') $r['path'] = (string) ($this->val($arg->value) ?? '');
                        if ($k === 'methods') $r['methods'] = $arg->value instanceof Expr\Array_ ? array_map(fn($i) => $this->val($i->value) ?? 'GET', $arg->value->items) : [$this->val($arg->value) ?? 'GET'];
                    }
                    $o[] = $r;
                }
                return $o;
            };
            $doc = function (?string $d): array {
                $o = [];
                if ($d && preg_match_all('~@Route\(\s*(?:path\s*=\s*)?"([^"]*)"(.*?)\)\s*$~ms', $d, $mm, PREG_SET_ORDER)) foreach ($mm as $m) {
                    $o[] = ['path' => $m[1], 'methods' => preg_match('~methods\s*=\s*\{?([^}]*)~', $m[2], $x) ? (preg_match_all('~[A-Z]+~', $x[1], $y) ? $y[0] : []) : []];
                }
                return $o;
            };
            $pre = ($read($c->attrGroups) ?: $doc($c->getDocComment()?->getText()))[0]['path'] ?? '';
            foreach ($c->getMethods() as $m) {
                foreach ($read($m->attrGroups) ?: $doc($m->getDocComment()?->getText()) as $r)
                    foreach ($r['methods'] ?: ['ANY'] as $verb) $this->route($f, $m, $verb, $pre . '/' . ltrim($r['path'], '/'), $this->dir($f) . '#' . $c->name . '.' . $m->name, 'symfony');
            }
        }
    }

    /** Laravel, Lumen, Slim and similar fluent routers. */
    private function walk(string $f, array $nodes, string $prefix, ?string $ctrl): void
    {
        foreach ($nodes as $n) {
            if (!$n instanceof Node) { if (is_array($n)) $this->walk($f, $n, $prefix, $ctrl); continue; }
            if ($n instanceof Stmt\Foreach_ && $this->loop($f, $n, $prefix, $ctrl)) continue;
            if ($n instanceof Expr\MethodCall || $n instanceof Expr\StaticCall || $n instanceof Expr\FuncCall) {
                [$root, $chain] = $this->chain($n);
                if ($root === null && $this->registers($f, $n, $prefix, $ctrl)) continue;
                if ($root !== null) {
                    $pre = $prefix; $cc = $ctrl; $grp = null; $hit = false;
                    foreach ($chain as [$name, $args, $node]) {
                        $a0 = isset($args[0]) ? $this->text($args[0]->value) : null;
                        $l = strtolower($name);
                        if ($l === 'prefix' && isset($args[0]) && !is_string($a0)) $pre = self::UNKNOWN;
                        elseif ($l === 'prefix' && is_string($a0)) $pre = rtrim($pre, '/') . '/' . trim($a0, '/');
                        elseif ($l === 'controller' && $a0) $cc = $a0;
                        elseif ($l === 'group') {
                            $hit = true;
                            $cb = end($args)->value ?? null; $p2 = $pre; $c2 = $cc;
                            if (count($args) > 1) {
                                if (is_string($a0)) $p2 = rtrim($pre, '/') . '/' . trim($a0, '/');
                                elseif (!$args[0]->value instanceof Expr\Array_) $p2 = self::UNKNOWN;
                                elseif ($args[0]->value instanceof Expr\Array_) foreach ($args[0]->value->items as $it) if ($it->key && $this->val($it->key) === 'prefix') $p2 = is_string($s = $this->text($it->value)) ? rtrim($pre, '/') . '/' . trim($s, '/') : self::UNKNOWN;
                            }
                            if ($cb instanceof Expr\Closure) $this->walk($f, $cb->stmts, $p2, $c2);
                            elseif ($cb instanceof Expr\ArrowFunction) $this->walk($f, [$cb->expr], $p2, $c2);
                        } elseif (isset(self::VERBS[$l]) && count($args) >= 2 && is_string($a0)) {
                            $hit = true;
                            $this->emit($f, $node, [self::VERBS[$l]], rtrim($pre, '/') . '/' . ltrim($a0, '/'), $args[1]->value, $cc, $root);
                        } elseif (in_array($l, ['map', 'match', 'addroute'], true) && count($args) >= 3 && is_string($p = $this->text($args[1]->value))) {
                            $hit = true;
                            $ms = $args[0]->value instanceof Expr\Array_ ? array_map(fn($i) => strtoupper((string) $this->text($i->value)), $args[0]->value->items) : [strtoupper((string) $a0)];
                            $this->emit($f, $node, $ms, rtrim($pre, '/') . '/' . ltrim($p, '/'), $args[2]->value, $cc, $root);
                        } elseif (in_array($l, ['resource', 'apiresource'], true) && is_string($a0) && isset($args[1])) {
                            $hit = true;
                            $cls = (string) $this->val($args[1]->value);
                            $segs = explode('.', $a0); $base = rtrim($pre, '/'); 
                            foreach ($segs as $i => $s) { $base .= "/$s"; if ($i < count($segs) - 1) $base .= '/{' . str_replace('-', '_', preg_replace(['~ies$~', '~s$~'], ['y', ''], $s)) . '}'; }
                            $one = $base . '/{' . str_replace('-', '_', preg_replace(['~ies$~', '~s$~'], ['y', ''], end($segs))) . '}';
                            $acts = ['index' => ['GET', $base], 'store' => ['POST', $base], 'show' => ['GET', $one], 'update' => ['PUT', $one], 'destroy' => ['DELETE', $one]];
                            if ($l === 'resource') $acts += ['create' => ['GET', "$base/create"], 'edit' => ['GET', "$one/edit"]];
                            foreach ($chain as [$n2, $a2]) if (in_array($n2, ['only', 'except'], true) && isset($a2[0])) {
                                $set = $a2[0]->value instanceof Expr\Array_ ? array_map(fn($i) => $this->val($i->value), $a2[0]->value->items) : [$this->val($a2[0]->value)];
                                $acts = array_filter($acts, fn($k) => in_array($k, $set, true) === ($n2 === 'only'), ARRAY_FILTER_USE_KEY);
                            }
                            foreach ($acts as $act => [$m, $p]) if ($h = $this->resolveClass($cls, $act)) $this->route($f, $node, $m, $p, $h, 'laravel');
                        } elseif (preg_match('~^([A-Z]+(\|[A-Z]+)*)$~', (string) $a0) && count($args) >= 3 && is_string($p = $this->text($args[1]->value)) && str_starts_with($p, '/') && $this->callable($args[2]->value)) {
                            $hit = true;
                            $this->emit($f, $node, explode('|', $a0), rtrim($pre, '/') . '/' . ltrim($p, '/'), $args[2]->value, $cc, $root);
                        } elseif (isset(self::VERBS[$l]) && count($args) >= 2 && $this->callable($args[1]->value) || in_array($l, ['map', 'match', 'addroute'], true) && count($args) >= 3 && $this->callable($args[2]->value)
                            || in_array($l, ['resource', 'apiresource'], true) && isset($args[1])) {
                            $hit = true;
                            $this->suspect($f, $node, 'the path is built while the program runs', true);
                        } elseif (is_string($a0) && str_starts_with($a0, '/') && count($args) === 2 && $this->callable($args[1]->value)) {
                            $hit = true;
                            $this->suspect($f, $node, "the call $name() is not one the scanner knows");
                        }
                    }
                    if ($hit) continue;
                }
            }
            foreach ($n->getSubNodeNames() as $k) { $s = $n->$k; if ($s instanceof Node) $this->walk($f, [$s], $prefix, $ctrl); elseif (is_array($s)) $this->walk($f, $s, $prefix, $ctrl); }
        }
    }

    private const UNKNOWN = "/\x01";

    /** One pass for each element of a list that is written in the source. */
    private function loop(string $f, Stmt\Foreach_ $n, string $prefix, ?string $ctrl): bool
    {
        $list = $this->follow($n->expr);
        if (!$list instanceof Expr\Array_ || count($list->items) > 400) return false;
        $this->used_lists[spl_object_id($list)] = 1;
        $was = $this->env;
        foreach ($list->items as $i => $it) {
            if (!$it) continue;
            if ($n->keyVar instanceof Expr\Variable) $this->env[$n->keyVar->name] = $it->key ?? new Scalar\Int_($i);
            $this->assign($n->valueVar, $it->value);
            $this->walk($f, $n->stmts, $prefix, $ctrl);
            $this->env = $was;
        }
        return true;
    }

    private function assign(Node $to, Node $v): void
    {
        if ($to instanceof Expr\Variable && is_string($to->name)) $this->env[$to->name] = $v;
        if ($to instanceof Expr\List_ || $to instanceof Expr\Array_) {
            $v = $this->follow($v);
            if ($v instanceof Expr\Array_) foreach ($to->items as $i => $t) if ($t) {
                $k = $t->key ? $this->val($t->key) : $i;
                foreach ($v->items as $j => $it) if ($it && ($it->key ? $this->val($it->key) : $j) === $k) $this->assign($t->value, $it->value);
            }
        }
    }

    /** A value that answers a request: a closure, or a class method, function or invokable class of this project. */
    private function callable(Node $h): bool
    {
        $h = $this->follow($h);
        if ($h instanceof Expr\Closure || $h instanceof Expr\ArrowFunction) return true;
        if ($h instanceof Expr\Array_) return count($h->items) === 2 && $h->items[0] && $h->items[1] && is_string($m = $this->text($h->items[1]->value)) && ($this->className($h->items[0]->value) !== '') && preg_match('~^\w+$~', $m);
        if ($h instanceof Expr\New_ || $h instanceof Expr\ClassConstFetch && $h->name instanceof Node\Identifier && $h->name->toString() === 'class') return $this->invokable($this->fq($h->class)) !== null;
        return is_string($v = $this->text($h)) && (preg_match('~^([\w\\\\]+)(?:@|::|:)(\w+)$~', $v, $m) ? $this->resolveClass($m[1], $m[2]) !== null : isset($this->functions[$v]));
    }

    private function className(Node $n): string
    {
        $n = $this->follow($n);
        if ($n instanceof Expr\New_) return $this->fq($n->class);
        if ($n instanceof Expr\Variable && $n->name === 'this') { $c = $this->up($n, Stmt\Class_::class); return $c && $c->name ? ltrim($c->namespacedName->toString(), '\\') : ''; }
        $v = $this->text($n);
        return is_string($v) && $this->classes !== [] && $this->resolveName($v) ? $v : $this->typeOf($n);
    }

    private function resolveName(string $c): bool
    {
        return isset($this->classes[ltrim($c, '\\')]) || count(array_filter(array_keys($this->classes), fn($k) => str_ends_with("\\$k", "\\" . ltrim($c, '\\')))) === 1;
    }

    /** The declared or constructed class of a variable or property. */
    private function typeOf(Node $n): string
    {
        $v = $this->follow($n);
        if ($v instanceof Expr\New_) return $this->fq($v->class);
        if ($v instanceof Expr\StaticCall) return $this->fq($v->class);
        if ($v instanceof Expr\Variable) for ($s = $this->up($v, Node\FunctionLike::class); $s; $s = $this->up($s, Node\FunctionLike::class)) foreach ($s->getParams() as $p) if ($p->var->name === $v->name) return $this->fq($p->type);
        if ($v instanceof Expr\PropertyFetch && $v->var instanceof Expr\Variable && $v->var->name === 'this' && $v->name instanceof Node\Identifier && ($c = $this->up($v, Stmt\Class_::class)) && $c->name) return $this->propType(ltrim($c->namespacedName->toString(), '\\'), $v->name->toString());
        return '';
    }

    private const NOT_ROUTER = '~(client|http|cache|mock|storage|redis|session|request|browser|guzzle|curl|logger|crawler)~i';

    /** A registration on something whose name says nothing: the shape of the call decides. */
    private function registers(string $f, Node $n, string $prefix, ?string $ctrl): bool
    {
        if ($n->isFirstClassCallable() || !$n->name instanceof Node\Identifier && !$n->name instanceof Node\Name) return false;
        $name = $n->name->toString(); $l = strtolower($name); $args = $n->getArgs();
        if (count($args) < 2 || $args[0]->unpack || $n instanceof Expr\FuncCall && !isset($this->functions[$name]) && function_exists($name)) return false;
        $on = $n instanceof Expr\MethodCall ? $this->root($n->var) . ' ' . $this->typeOf($n->var) : ($n instanceof Expr\StaticCall ? $this->fq($n->class) : '');
        if (preg_match(self::NOT_ROUTER, $on)) return false;
        $a0 = $this->text($args[0]->value);
        $verbs = $args[0]->value instanceof Expr\Array_ ? array_map(fn($i) => $i ? $this->text($i->value) : null, $args[0]->value->items) : (is_string($a0) ? explode('|', $a0) : []);
        $verbs = $verbs && !array_filter($verbs, fn($v) => !is_string($v) || !isset(self::VERBS[strtolower($v)])) ? array_map('strtoupper', $verbs) : [];
        $fw = 'custom';
        $done = function () use ($l) { $this->used[$l] = 1; return true; };
        if ($verbs && count($args) >= 3 && $this->callable($args[2]->value)) {
            if (!is_string($p = $this->text($args[1]->value))) return $this->suspect($f, $n, 'the path is built while the program runs', true);
            if (!str_starts_with($p, '/')) return false;
            $this->emit($f, $n, $verbs, rtrim($prefix, '/') . $p, $args[2]->value, $ctrl, $fw);
            return $done();
        }
        if ($l === 'group' && is_string($a0) && str_starts_with($a0, '/') && ($cb = end($args)->value) instanceof Expr\Closure) { $this->walk($f, $cb->stmts, rtrim($prefix, '/') . '/' . trim($a0, '/'), $ctrl); return true; }
        if (!$this->callable($args[1]->value)) return false;
        if (isset(self::VERBS[$l]) && is_string($a0) && str_starts_with($a0, '/')) { $this->emit($f, $n, [self::VERBS[$l]], rtrim($prefix, '/') . $a0, $args[1]->value, $ctrl, $fw); return $done(); }
        if (is_string($a0) && str_starts_with($a0, '/')) return $this->suspect($f, $n, 'it looks like a registration on a router the scanner does not know');
        if ($a0 === null && isset(self::VERBS[$l]) && preg_match('~rout|app~i', $on)) return $this->suspect($f, $n, 'the path is built while the program runs', true);
        return false;
    }

    private function suspect(string $f, Node $n, string $why, bool $sure = false, string $route = '', array $cands = []): bool
    {
        $fn = $this->up($n, Node\FunctionLike::class);
        while ($fn && !$fn instanceof Stmt\ClassMethod && !$fn instanceof Stmt\Function_) $fn = $this->up($fn, Node\FunctionLike::class);
        $own = '';  // inside a helper whose parameters hold the path, the calls of the helper are what counts
        if ($fn) foreach ($fn->getParams() as $p) if ($this->find->findFirst([$n], fn($x) => $x instanceof Expr\Variable && $x->name === $p->var->name)) $own = strtolower($fn->name->toString());
        $text = preg_replace('~\s+~', ' ', (new PhpParser\PrettyPrinter\Standard())->prettyPrint([$n]));
        $this->res['suspects'][$f . ':' . $n->getStartFilePos() . $route] = ['file' => $f, 'line' => $n->getStartLine(), 'text' => mb_substr($text, 0, 240), 'why' => $why, 'in_func' => $this->inside($f, $n), 'sure' => $sure, 'route' => $route, 'candidates' => $cands, 'wrapper' => $own];
        return true;
    }

    private function inside(string $f, Node $n): string
    {
        for (; $n; $n = $n->getAttribute('parent')) {
            if ($n instanceof Stmt\Function_) return $this->dir($f) . '#' . $n->name;
            if ($n instanceof Stmt\ClassMethod && ($c = $n->getAttribute('parent')) instanceof Stmt\ClassLike && $c->name) return $this->dir($f) . '#' . $c->name . '.' . $n->name;
        }
        return $this->dir($f) . '#' . basename($f);
    }

    /** Route tables: lists in which a path stands next to a class method of this project. */
    private function tables(string $f, array $ast): void
    {
        $path = fn($v) => is_string($v) && preg_match('~^(?:([A-Z]+(?:\|[A-Z]+)*)\s+)?(/\S*)$~', $v, $m) ? [$m[1] !== '' ? explode('|', $m[1]) : ['ANY'], $m[2]] : null;
        foreach ($this->find->findInstanceOf($ast, Expr\Array_::class) as $a) {
            for ($p = $a, $skip = false; $p; $p = $p->getAttribute('parent')) $skip = $skip || isset($this->used_lists[spl_object_id($p)]);
            if ($skip) continue;
            $named = []; $list = [];
            foreach ($a->items as $i => $it) {
                if (!$it) continue;
                $k = $it->key ? $this->text($it->key) : $i;
                if (is_string($k)) $named[strtolower($k)] = $it->value; else $list[$k] = $it->value;
                if (!is_string($k) || !($r = $path($k))) continue;
                $outer = $a->getAttribute('parent') instanceof Node\ArrayItem && $a->getAttribute('parent')->key ? $this->text($a->getAttribute('parent')->key) : null;
                if (is_string($outer) && isset(self::VERBS[strtolower($outer)])) $r[0] = [strtoupper($outer)];
                if ($this->callable($it->value)) $this->emit($f, $it, $r[0], $r[1], $it->value, null, 'table');
                elseif ($it->value instanceof Expr\Array_) foreach ($it->value->items as $x) if ($x && $x->key && is_string($v = $this->text($x->key)) && isset(self::VERBS[strtolower($v)]) && $this->callable($x->value)) $this->emit($f, $x, [strtoupper($v)], $r[1], $x->value, null, 'table');
            }
            $pick = function (array $names) use ($named) { foreach ($names as $x) if (isset($named[$x])) return $named[$x]; return null; };
            $p = $pick(['path', 'uri', 'url', 'pattern', 'route']); $h = $pick(['handler', 'controller', 'callback', 'uses', 'callable', 'action']); $v = $pick(['method', 'methods', 'verb', 'http_method']);
            if ($h && isset($named['controller'], $named['action'])) $h = new Expr\Array_([new Node\ArrayItem($named['controller']), new Node\ArrayItem($named['action'])], $a->getAttributes());
            if (!$p && isset($list[0], $list[1], $list[2])) { [$v, $p, $h] = [$list[0], $list[1], $list[2]]; if (isset($list[3]) && !$this->callable($h)) $h = new Expr\Array_([new Node\ArrayItem($list[2]), new Node\ArrayItem($list[3])], $a->getAttributes()); }
            if (!$p || !$h || !($r = $path($this->text($p))) || !$this->callable($h)) continue;
            $ms = $v instanceof Expr\Array_ ? array_map(fn($i) => $i ? $this->text($i->value) : null, $v->items) : ($v ? explode('|', (string) $this->text($v)) : $r[0]);
            $ms = array_filter($ms, fn($m) => is_string($m) && isset(self::VERBS[strtolower($m)]));
            if ($ms) $this->emit($f, $a, array_map('strtoupper', $ms), $r[1], $h, null, 'table');
        }
    }

    /** Code that looks at the request path itself instead of using a router. */
    private function comparisons(string $f, array $ast): void
    {
        $known = array_flip(array_column($this->res['routes'], 'path'));
        $lit = fn(?Node $e) => $e && is_string($v = $this->val($e)) && strlen($v) > 1 && preg_match('~^[/#\~^\\\\]*/[\w{(\[\\\\]~', $v) && !isset($known[$v]);
        $req = function (Node $e) use (&$req): bool {
            $e = $this->follow($e);
            return $this->find->findFirst([$e], fn($x) => $x instanceof Scalar\String_ && in_array($x->value, ['REQUEST_URI', 'PATH_INFO', 'REDIRECT_URL'], true)
                || $x instanceof Expr\MethodCall && $x->name instanceof Node\Identifier && in_array($x->name->toString(), ['getPathInfo', 'getRequestUri', 'getRequestTarget', 'getPath'], true)
                || $x instanceof Expr\Variable && is_string($x->name) && preg_match('~^(request_?)?(uri|path|url|route)$~i', $x->name)) !== null;
        };
        $why = 'the code compares the request path itself';
        $apart = [];
        $reads = $this->find->findFirst($ast, fn($x) => $x instanceof Scalar\String_ && in_array($x->value, ['REQUEST_URI', 'PATH_INFO'], true) || $x instanceof Expr\MethodCall && $x->name instanceof Node\Identifier && in_array($x->name->toString(), ['getPathInfo', 'getRequestUri', 'getRequestTarget'], true)) !== null;
        $one = array_flip(array_column(array_filter($this->res['routes'], fn($r) => !str_ends_with($r['path'], '*')), 'handler'));
        foreach ($this->find->find($ast, fn($x) => $x instanceof Expr\BinaryOp\Identical || $x instanceof Expr\BinaryOp\Equal || $x instanceof Stmt\Switch_ || $x instanceof Expr\Match_ || $x instanceof Expr\FuncCall || $x instanceof Expr\Assign) as $n) {
            if ($n instanceof Expr\Assign) {
                if ($n->var instanceof Expr\ArrayDimFetch && in_array($this->val($n->var->dim), ['REQUEST_URI', 'PATH_INFO'], true)) $this->suspect($f, $n, 'the code changes the request path before it passes the request on, so the routes behind it have another path outside');
                continue;
            }
            if ($n instanceof Expr\BinaryOp) { if ($lit($n->left) && $req($n->right) || $lit($n->right) && $req($n->left)) $this->suspect($f, $n, $why); }
            elseif ($n instanceof Stmt\Switch_) { if ($req($n->cond)) foreach ($n->cases as $c) if ($lit($c->cond)) $this->suspect($f, $c, $why); }
            elseif ($n instanceof Expr\Match_) { if ($req($n->cond)) foreach ($n->arms as $arm) foreach ($arm->conds ?? [] as $c) if ($lit($c) || $c instanceof Expr\Array_ && array_filter($c->items, fn($i) => $i && $lit($i->value))) { $this->suspect($f, $arm, $why); break; } }
            elseif (!$n->isFirstClassCallable() && in_array($this->fq($n->name), ['preg_match', 'str_starts_with', 'fnmatch'], true) && count($n->args) >= 2 && ($lit($n->args[0]->value) && $req($n->args[1]->value) || $lit($n->args[1]->value) && $req($n->args[0]->value))) $this->suspect($f, $n, $why);
            elseif (!$n->isFirstClassCallable() && in_array($this->fq($n->name), ['preg_match', 'explode', 'preg_split', 'sscanf'], true) && array_filter(array_slice($n->args, 0, 2), fn($x) => !$x->value instanceof Scalar\String_ && $req($x->value))) {
                $in = $this->inside($f, $n);  // a handler registered for one path may read a value from it; this is no routing
                if (!isset($apart[$in]) && !isset($one[$in]) && ($reads || preg_match('~(rout|dispatch)~i', $in))) { $apart[$in] = 1; $this->suspect($f, $n, 'the code takes the request path apart itself'); }
            }
        }
    }

    private function chain(Node $n): array
    {
        $c = [];
        while ($n instanceof Expr\MethodCall) {
            if (!$n->name instanceof Node\Identifier) return [null, []];
            array_unshift($c, [$n->name->toString(), $n->isFirstClassCallable() ? [] : $n->getArgs(), $n]);
            $n = $n->var;
        }
        if ($n instanceof Expr\StaticCall && $n->name instanceof Node\Identifier && preg_match('~(^|\\\\)(Route|Router|SimpleRouter|Flight)$~', $this->fq($n->class))) {
            array_unshift($c, [$n->name->toString(), $n->getArgs(), $n]);
            return ['laravel', $c];
        }
        $name = $n instanceof Expr\Variable && is_string($n->name) ? $n->name : ($n instanceof Expr\PropertyFetch && $n->name instanceof Node\Identifier ? $n->name->toString() : '');
        if (in_array(strtolower($name), self::ROUTERS, true)) return ['fluent', $c];
        $type = $c ? $this->typeOf($n) : '';
        return [preg_match('~(^|\\\\)(\w*Router|RouteCollector(Proxy)?|RouteBuilder|RouteCollection|Slim|App|AppFactory|Klein)(Interface)?$~', $type) && !preg_match(self::NOT_ROUTER, $type) ? 'fluent' : null, $c];
    }

    private function resolveClass(string $cls, string $m): ?string
    {
        if (isset($this->classes[$cls])) return $this->methodId($cls, $m);
        $hits = array_filter(array_keys($this->classes), fn($k) => str_ends_with("\\$k", "\\" . ltrim($cls, '\\')));
        return count($hits) === 1 ? $this->methodId(reset($hits), $m) : null;
    }

    /** The concrete method behind an invokable class, also when a base class implements __invoke as a template method. */
    private function invokable(string $cls): ?string
    {
        $c = $this->classes[ltrim($cls, '\\')] ?? null;
        if ($c) foreach (['__invoke', 'handle', 'action', 'execute', 'run'] as $m) if ($c[1]->getMethod($m)) return $c[0] . ".$m";
        return $this->resolveClass($cls, '__invoke');
    }

    private function emit(string $f, Node $n, array $methods, string $path, Node $h, ?string $ctrl, string $fw): void
    {
        $id = null; $lit = false; $this->cands = [];
        $h = $this->follow($h);
        if ($h instanceof Expr\Closure || $h instanceof Expr\ArrowFunction) {
            $lit = true;
            if (!($id = $h->getAttribute('route_id'))) {
                $hf = $this->file($h);
                $in = isset($this->bodies[$this->dir($hf) . '#' . basename($hf)]) ? $this->dir($hf) . '#' . basename($hf) : $this->inside($hf, $h);
                $i = 1;
                while (isset($this->bodies[$id = $in . '$' . $i])) $i++;
                $this->bodies[$id] = [$h, null, $hf]; $h->setAttribute('route_id', $id);
            }
        } elseif ($h instanceof Expr\Array_ && count($h->items) >= 2) $id = $this->resolveClass($this->className($h->items[0]->value), (string) $this->text($h->items[1]->value));
        elseif (is_string($v = $this->text($h))) {
            if (preg_match('~^(.+?)(?:@|::|:)(\w+)$~', $v, $m)) $id = $this->resolveClass($m[1], $m[2]);
            elseif ($ctrl) $id = $this->resolveClass($ctrl, $v);
            $id ??= $this->invokable($v) ?? ($this->functions[$v] ?? null);
        } elseif ($h instanceof Expr\New_) $id = $this->invokable($this->fq($h->class));
        if ($id && !$lit) $id = $this->real($id);
        if (str_contains($path, "\x01")) { $this->suspect($f, $n, 'the prefix of its route group is built while the program runs', true); return; }
        foreach ($methods as $m) {
            $this->route($f, $n, $m, $path, $id, $fw === 'fluent' ? 'slim-like' : $fw, $lit);
            if (!$id && $this->cands) $this->suspect($f, $n, 'its handler is not certain', true, strtoupper($m) . ' ' . end($this->res['routes'])['path'], $this->cands);
        }
    }

    /** A method without a body belongs to an interface or abstract class: take the class that the project binds to it, or keep all as candidates. */
    private function real(string $id): ?string
    {
        [$node, $cls] = $this->bodies[$id] ?? [null, null];
        if (!$node instanceof Stmt\ClassMethod || $node->stmts !== null) return $id;
        $to = array_keys($this->bound[$cls] ?? []) ?: array_filter(array_keys($this->classes), fn($c) => in_array($cls, $this->parents($c), true) && $this->classes[$c][1] instanceof Stmt\Class_ && !$this->classes[$c][1]->isAbstract());
        $ids = array_values(array_unique(array_filter(array_map(fn($c) => $this->methodId($c, $node->name->toString()), $to))));
        if (count($ids) === 1) return $ids[0];
        $this->cands = $ids;
        return null;
    }

    private function httpLike(Node $n): bool
    {
        if (!$n instanceof Node\FunctionLike) return false;
        foreach ($n->getParams() as $p) if (preg_match('~(Request|RequestInterface|ResponseInterface)$~', $this->fq($p->type))) return true;
        return (bool) preg_match('~(Response|ResponseInterface)$~', $this->fq($n->getReturnType()));
    }

    private function handler(string $id, string $verb): array
    {
        $h = ['params' => [], 'body_type' => '', 'responses' => [], 'methods' => [], 'reach' => []];
        $seen = [];
        $todo = [[$id, 3]];
        while ($todo) {
            [$cur, $depth] = array_shift($todo);
            if (isset($seen[$cur]) || !isset($this->bodies[$cur])) continue;
            $seen[$cur] = 1; $h['reach'][] = $cur;
            [$node, $cls] = $this->bodies[$cur];
            $this->inspect($h, $cur, $node, $cls, $verb);
            if ($depth) foreach ($this->find->find([$node], fn($n) => $n instanceof Expr\MethodCall || $n instanceof Expr\StaticCall) as $c) {
                $t = $this->target($c, $cls, $node);
                if ($t && ($cls && str_starts_with($t, $this->classes[$cls][0] . '.') || $this->httpLike($this->bodies[$t][0] ?? $c))) $todo[] = [$t, $depth - 1];
                if ($t && str_ends_with($t, '.action') === false && $c instanceof Expr\MethodCall && $c->var instanceof Expr\Variable && $c->var->name === 'this') $todo[] = [$t, $depth - 1];
            }
            // Slim skeleton style: an inherited __invoke dispatching to action() of the concrete class.
        }
        return $h;
    }

    private function param(array &$h, string $name, string $in, ?Node $d, string $src, ?string $rules = null): void
    {
        $def = $d ? $this->val($d) : null;
        $def = is_bool($def) ? ($def ? 'true' : 'false') : ($def === null ? null : (string) $def);
        foreach ($h['params'] as &$p) if ($p['name'] === $name && $p['in'] === $in) { $p['default'] ??= $def; if ($rules) $p['rules'] = $rules; return; }
        $h['params'][] = ['name' => $name, 'in' => $in, 'default' => $def, 'source' => $src] + ($rules ? ['rules' => $rules] : []);
    }

    private function inspect(array &$h, string $id, Node $node, ?string $cls, string $verb): void
    {
        $bodyIn = in_array($verb, ['GET', 'HEAD', 'DELETE'], true) ? 'query' : 'form';
        $vars = []; // variables holding whole input maps
        if ($node instanceof Node\FunctionLike) foreach ($node->getParams() as $p) {
            $t = $this->fq($p->type);
            if (isset($this->classes[$t]) && ($rm = $this->classes[$t][1]->getMethod('rules'))) foreach ($this->find->findInstanceOf($rm->stmts ?? [], Stmt\Return_::class) as $r) $this->rules($h, $r->expr, $bodyIn, $this->classes[$t][0] . '.rules');
            foreach ($p->attrGroups as $g) foreach ($g->attrs as $a) {
                if (str_ends_with($a->name->toString(), 'MapQueryParameter')) $this->param($h, $p->var->name, 'query', $p->default, $id);
                if (str_ends_with($a->name->toString(), 'MapRequestPayload') && isset($this->classes[$t])) $h['body_type'] = $this->classes[$t][0];
            }
        }
        foreach ($this->find->find([$node], fn() => true) as $n) {
            if ($n instanceof Expr\Assign && $n->var instanceof Expr\Variable && is_string($n->var->name)) {
                $s = $n->expr;
                foreach ($this->find->findInstanceOf([$s], Expr\MethodCall::class) as $m) if ($m->name instanceof Node\Identifier) {
                    if ($m->name->toString() === 'getQueryParams') $vars[$n->var->name] = 'query';
                    if (in_array($m->name->toString(), ['getParsedBody', 'toArray'], true) && preg_match('~request~i', $this->root($m))) $vars[$n->var->name] = 'body';
                }
                if ($s instanceof Expr\FuncCall && $this->fq($s->name) === 'json_decode') $vars[$n->var->name] = 'body';
            }
            if ($n instanceof Expr\ArrayDimFetch && $n->dim && is_string($k = $this->val($n->dim))) {
                $b = $n->var; $in = null;
                if ($b instanceof Expr\Variable) $in = ['_GET' => 'query', '_POST' => 'form', '_REQUEST' => 'query', 'args' => null][$b->name] ?? $vars[$b->name] ?? null;
                if ($b instanceof Expr\MethodCall && $b->name instanceof Node\Identifier && $b->name->toString() === 'getQueryParams') $in = 'query';
                if ($in) { $par = $n->getAttribute('parent'); $this->param($h, $k, $in, $par instanceof Expr\BinaryOp\Coalesce && $par->left === $n ? $par->right : null, $id); }
            }
            if ($n instanceof Expr\MethodCall && $n->name instanceof Node\Identifier && !$n->isFirstClassCallable()) {
                $m = $n->name->toString(); $args = $n->getArgs(); $k = isset($args[0]) ? $this->val($args[0]->value) : null;
                $rootName = $this->root($n);
                $bag = $n->var instanceof Expr\PropertyFetch && $n->var->name instanceof Node\Identifier ? $n->var->name->toString() : '';
                if (is_string($k) && preg_match('~request|^req$~i', $rootName)) {
                    $in = match (true) {
                        $bag === 'query' => 'query', $bag === 'headers' => 'header', in_array($bag, ['request', 'payload'], true) && $rootName !== $bag => 'form', $bag === 'attributes' => 'path', $bag === 'files' => 'form',
                        $m === 'query' => 'query', in_array($m, ['header', 'getHeaderLine', 'getHeader'], true) => 'header', $m === 'route' => 'path', $m === 'file' => 'form',
                        in_array($m, ['input', 'get', 'integer', 'boolean', 'string', 'post', 'has', 'filled'], true) => $bodyIn, default => null };
                    if ($in && !in_array($bag, ['session', 'cookies', 'server'], true)) $this->param($h, $k, $in, $args[1]->value ?? null, $id);
                }
                if ($m === 'validate' && isset($args[0])) foreach ($args as $a) $this->rules($h, $a->value, $bodyIn, $id);
                if ($m === 'json') $this->resp($h, $this->status($args[1]->value ?? null, 200), $args[0]->value ?? null, [], $id);
                if ($m === 'withStatus' && ($s = $this->status($args[0]->value ?? null, 0))) $this->resp($h, $s, null, [], $id);
                if ($m === 'noContent') $this->resp($h, 204, null, [], $id);
            }
            if ($n instanceof Expr\New_ && $n->class instanceof Node\Name) {
                $c = $n->class->getLast(); $args = $n->getArgs();
                if ($c === 'JsonResponse') $this->resp($h, $this->status($args[1]->value ?? null, 200), $args[0]->value ?? null, [], $id);
                elseif ($c === 'Response' && isset($args[0])) { $s = $this->status($args[1]->value ?? null, 0) ?: $this->status($args[0]->value, 0); if ($s) $this->resp($h, $s, null, [], $id); }
                elseif (isset(self::EXC[$c]) || $c === 'HttpException') $this->resp($h, self::EXC[$c] ?? $this->status($args[0]->value ?? null, 500), null, array_values(array_filter(array_map(fn($a) => $this->val($a->value), $args), 'is_string')), $id);
            }
            if ($n instanceof Expr\MethodCall && $n->name instanceof Node\Identifier && $n->name->toString() === 'createNotFoundException') $this->resp($h, 404, null, array_filter([$this->val($n->getArgs()[0]->value ?? null)], 'is_string'), $id);
            if ($n instanceof Expr\FuncCall && $n->name instanceof Node\Name) {
                $c = $n->name->toString(); $args = $n->isFirstClassCallable() ? [] : $n->getArgs();
                if (in_array($c, ['abort', 'abort_if', 'abort_unless', 'http_response_code'], true)) foreach ($args as $i => $a) if ($s = $this->status($a->value, 0)) { $msg = isset($args[$i + 1]) ? $this->val($args[$i + 1]->value) : null; $this->resp($h, $s, null, is_string($msg) ? [$msg] : [], $id); break; }
            }
            if ($n instanceof Stmt\Return_ && $n->expr) {
                $e = $n->expr;
                if ($e instanceof Expr\Array_ && $this->keys($e) && $id === $h['reach'][0]) $this->resp($h, 200, $e, [], $id);
                if ($e instanceof Expr\New_ && $e->class instanceof Node\Name && isset($this->classes[$this->fq($e->class)]) && preg_match('~(Resource|Collection)$~', $e->class->getLast())) $this->resp($h, 200, $e, [], $id);
            }
        }
    }

    private function root(Node $n): string
    {
        while ($n instanceof Expr\MethodCall || $n instanceof Expr\PropertyFetch) {
            $v = $n->var;
            if ($v instanceof Expr\Variable && $v->name === 'this' && $n instanceof Expr\PropertyFetch && $n->name instanceof Node\Identifier) return $n->name->toString();
            $n = $v;
        }
        if ($n instanceof Expr\Variable && is_string($n->name)) return $n->name;
        return $n instanceof Expr\FuncCall && $n->name instanceof Node\Name ? $n->name->toString() : '';
    }

    private function status(?Node $n, int $d): int { $v = $n ? $this->val($n) : null; return is_int($v) && $v >= 100 && $v <= 599 ? $v : $d; }

    private function rules(array &$h, ?Node $e, string $in, string $src): void
    {
        if (!$e instanceof Expr\Array_) return;
        $pr = new PhpParser\PrettyPrinter\Standard();
        foreach ($e->items as $i) if ($i && $i->key && is_string($k = $this->val($i->key))) {
            $r = $i->value instanceof Expr\Array_ ? implode('|', array_map(fn($x) => $x ? (string) ($this->val($x->value) ?? $pr->prettyPrintExpr($x->value)) : '', $i->value->items)) : (string) ($this->val($i->value) ?? '');
            $this->param($h, $k, $in, null, $src, $r ?: 'present');
        }
    }

    private function resp(array &$h, int $s, ?Node $payload, array $strings, string $src): void
    {
        $r = ['status' => $s, 'type_id' => '', 'swag_id' => '', 'list' => false, 'keys' => $this->keys($payload), 'strings' => array_values($strings), 'source' => $src];
        if ($payload instanceof Expr\Array_) foreach ($payload->items as $i) if ($i && $i->key && is_string($v = $this->val($i->value))) $r['strings'][] = $v;
        if ($payload instanceof Expr\New_ && isset($this->classes[$c = $this->fq($payload->class)])) { $r['type_id'] = $this->classes[$c][0]; $r['swag_id'] = $this->classes[$c][1]->name->toString(); }
        foreach ($h['responses'] as $q) if ($q['status'] === $s && $q['keys'] === $r['keys'] && $q['strings'] === $r['strings'] && $q['type_id'] === $r['type_id']) return;
        $h['responses'][] = $r;
    }

    private function env(): void
    {
        $o = [];
        foreach ($this->asts as $f => $ast) foreach ($this->find->find($ast, fn($n) => $n instanceof Expr\FuncCall || $n instanceof Expr\ArrayDimFetch) as $n) {
            $k = null; $d = null;
            if ($n instanceof Expr\FuncCall && in_array($this->fq($n->name), ['getenv', 'env'], true) && !$n->isFirstClassCallable()) { $a = $n->getArgs(); $k = isset($a[0]) ? $this->val($a[0]->value) : null; $d = $this->fq($n->name) === 'env' && isset($a[1]) ? $this->val($a[1]->value) : null; }
            if ($n instanceof Expr\ArrayDimFetch && $n->var instanceof Expr\Variable && $n->var->name === '_ENV' && $n->dim) $k = $this->val($n->dim);
            if (is_string($k)) {
                $p = $n->getAttribute('parent');
                if ($d === null && ($p instanceof Expr\BinaryOp\Coalesce || $p instanceof Expr\Ternary && $p->if === null)) $d = $this->val($p instanceof Expr\Ternary ? $p->else : $p->right);
                $d = is_bool($d) ? ($d ? 'true' : 'false') : ($d === null ? null : (string) $d);
                if (!isset($o[$k])) $o[$k] = ['name' => $k, 'default' => $d, 'source' => $this->dir($f) . '#' . basename($f)]; elseif ($o[$k]['default'] === null) $o[$k]['default'] = $d;
            }
        }
        ksort($o);
        $this->res['env'] = array_values($o);
    }
}
