#!/usr/bin/env bats

@test "a tool run from another directory" {
  tool="$BATS_TEST_DIRNAME/../second/where-tool"
  mkdir -p "$BATS_TEST_TMPDIR/elsewhere"
  cd "$BATS_TEST_TMPDIR/elsewhere"
  run "$tool"
  [ "$output" = "elsewhere" ]
}
