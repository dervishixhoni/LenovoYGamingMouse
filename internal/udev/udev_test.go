package udev

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestInstall(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "70-lenovo-y-mouse.rules")
	if err := Install(path); err != nil {
		t.Fatalf("Install failed: %v", err)
	}
	got, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("ReadFile failed: %v", err)
	}
	s := string(got)
	for _, want := range []string{`ATTRS{idVendor}=="17ef"`, `ATTRS{idProduct}=="608e"`, `TAG+="uaccess"`} {
		if !strings.Contains(s, want) {
			t.Fatalf("rule missing %q: %s", want, s)
		}
	}
}
