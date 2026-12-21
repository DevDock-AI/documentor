<?php

use Shop\Items;

return [
    ['GET', '/list/a', [Items::class, 'index']],
    ['POST', '/list/b', [Items::class, 'show']],
];
