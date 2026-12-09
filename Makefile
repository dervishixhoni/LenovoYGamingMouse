BIN := lymouse
VERSION := $(shell git describe --tags --always --dirty --exclude repo 2>/dev/null || echo dev)
LDFLAGS := -s -w -X main.version=$(VERSION)

build:
	CGO_ENABLED=0 go build -trimpath -ldflags="$(LDFLAGS)" -o $(BIN) ./cmd/lymouse

build-gtk:
	CGO_ENABLED=1 go build -trimpath -ldflags="$(LDFLAGS)" -o $(BIN)-gtk ./cmd/lymouse-gtk

install-gtk: build-gtk
	scripts/install-gtk.sh ./$(BIN)-gtk

check:
	scripts/check.sh

check-gtk:
	scripts/check.sh gtk

.PHONY: build build-gtk install-gtk check check-gtk
