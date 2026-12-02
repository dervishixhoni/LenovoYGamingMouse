// Package hidraw provides minimal Linux hidraw sysfs discovery, feature
// report ioctls, and deadline-aware input report reads.
package hidraw

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

// Info describes one hidraw device node (one USB HID interface).
type Info struct {
	Path       string
	VID, PID   uint16
	Interface  int
	Product    string
	Descriptor []byte
}

// Enumerate lists hidraw nodes matching vid:pid.
func Enumerate(vid, pid uint16) ([]Info, error) {
	nodes, err := filepath.Glob("/sys/class/hidraw/hidraw*")
	if err != nil {
		return nil, err
	}
	want := fmt.Sprintf("HID_ID=0003:%08X:%08X", vid, pid)
	var out []Info
	for _, n := range nodes {
		dev, err := filepath.EvalSymlinks(filepath.Join(n, "device"))
		if err != nil {
			continue
		}
		ue, err := os.ReadFile(filepath.Join(dev, "uevent"))
		if err != nil || !strings.Contains(strings.ToUpper(string(ue)), want) {
			continue
		}
		intf := filepath.Dir(dev)
		ifn, err := readHex(filepath.Join(intf, "bInterfaceNumber"))
		if err != nil {
			continue
		}
		product, _ := os.ReadFile(filepath.Join(filepath.Dir(intf), "product"))
		desc, _ := os.ReadFile(filepath.Join(dev, "report_descriptor"))
		out = append(out, Info{
			Path:       "/dev/" + filepath.Base(n),
			VID:        vid,
			PID:        pid,
			Interface:  ifn,
			Product:    strings.TrimSpace(string(product)),
			Descriptor: desc,
		})
	}
	return out, nil
}

func readHex(p string) (int, error) {
	b, err := os.ReadFile(p)
	if err != nil {
		return 0, err
	}
	v, err := strconv.ParseInt(strings.TrimSpace(string(b)), 16, 32)
	return int(v), err
}

// Device is an open hidraw node.
type Device struct {
	f *os.File
}

// Open opens a hidraw node read/write in non-blocking mode so reads honour deadlines.
func Open(path string) (*Device, error) {
	fd, err := syscall.Open(path, syscall.O_RDWR|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, &os.PathError{Op: "open", Path: path, Err: err}
	}
	return &Device{f: os.NewFile(uintptr(fd), path)}, nil
}

// Close closes the underlying file descriptor.
func (d *Device) Close() error { return d.f.Close() }

// Read reads one input report, waiting up to timeout. Returns (nil, nil) on timeout.
func (d *Device) Read(timeout time.Duration) ([]byte, error) {
	if err := d.f.SetReadDeadline(time.Now().Add(timeout)); err != nil {
		return nil, err
	}
	buf := make([]byte, 256)
	n, err := d.f.Read(buf)
	if errors.Is(err, os.ErrDeadlineExceeded) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return buf[:n], nil
}

// Drain discards any queued input reports.
func (d *Device) Drain() {
	for {
		b, err := d.Read(time.Millisecond)
		if b == nil || err != nil {
			return
		}
	}
}

func ioc(dir, nr, size uintptr) uintptr {
	return dir<<30 | size<<16 | uintptr('H')<<8 | nr
}

func (d *Device) ioctl(req uintptr, buf []byte) error {
	rc, err := d.f.SyscallConn()
	if err != nil {
		return err
	}
	var errno syscall.Errno
	cerr := rc.Control(func(fd uintptr) {
		_, _, errno = syscall.Syscall(syscall.SYS_IOCTL, fd, req, uintptr(unsafe.Pointer(&buf[0])))
	})
	if cerr != nil {
		return cerr
	}
	if errno != 0 {
		return errno
	}
	return nil
}

// SetFeature sends a HID feature report via HIDIOCSFEATURE. buf[0] holds the report ID.
func (d *Device) SetFeature(buf []byte) error {
	if len(buf) == 0 {
		return errors.New("empty feature buffer")
	}
	return d.ioctl(ioc(3, 0x06, uintptr(len(buf))), buf)
}
