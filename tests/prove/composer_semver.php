<?php

require 'phar://' . $argv[1] . '/vendor/autoload.php';

$parser = new Composer\Semver\VersionParser();
while (($line = fgets(STDIN)) !== false) {
    [$constraint, $version, $other] = json_decode($line);
    try {
        $normalized = $parser->normalize($version);
    } catch (UnexpectedValueException) {
        echo "no version\n";
        continue;
    }
    try {
        $parsed = $parser->parseConstraints($constraint);
    } catch (UnexpectedValueException) {
        echo "no constraint\n";
        continue;
    }
    $matches = $parsed->matches(new Composer\Semver\Constraint\Constraint('==', $normalized));
    echo $matches ? "yes\n" : "no\n";
}
