package mouse

import (
	"errors"
	"fmt"
	"os"
	"time"

	"github.com/dervishixhoni/LenovoYGamingMouse/internal/hidraw"
	"github.com/dervishixhoni/LenovoYGamingMouse/internal/udev"
)

// Status describes whether the mouse is connected and accessible via hidraw.
type Status struct {
	Connected  bool
	Accessible bool
	Path       string
	Product    string
}

// Probe checks sysfs and permissions for interface 1 of the Lenovo Y Gaming Optical Mouse.
func Probe() (Status, error) {
	infos, err := hidraw.Enumerate(VID, PID)
	if err != nil {
		return Status{}, err
	}
	for _, info := range infos {
		if info.Interface != VendorInterface {
			continue
		}
		st := Status{
			Connected: true,
			Path:      info.Path,
			Product:   info.Product,
		}
		dev, err := hidraw.Open(info.Path)
		if err == nil {
			_ = dev.Close()
			st.Accessible = true
		} else if !errors.Is(err, os.ErrPermission) {
			return st, err
		}
		return st, nil
	}
	return Status{Connected: udev.IsConnected()}, nil
}

// Client communicates with interface 1 (/dev/hidrawN) of the mouse.
type Client struct {
	dev  *hidraw.Device
	Info hidraw.Info
}

// Open finds and opens interface 1 of the Lenovo Y Gaming Optical Mouse.
func Open() (*Client, error) {
	infos, err := hidraw.Enumerate(VID, PID)
	if err != nil {
		return nil, err
	}
	for _, info := range infos {
		if info.Interface != VendorInterface {
			continue
		}
		dev, err := hidraw.Open(info.Path)
		if err != nil {
			if errors.Is(err, os.ErrPermission) {
				return nil, fmt.Errorf("permission denied on %s (run: sudo lymouse setup-udev): %w", info.Path, err)
			}
			return nil, err
		}
		return &Client{dev: dev, Info: info}, nil
	}
	return nil, errors.New("Lenovo Y Gaming Optical Mouse (17ef:608e) not found")
}

// Close closes the underlying hidraw device.
func (c *Client) Close() error {
	return c.dev.Close()
}

// SendFeature transmits an 8-byte command wrapped with report ID 0.
func (c *Client) SendFeature(cmd [8]byte) error {
	return c.dev.SetFeature(WrapFeature(cmd))
}

// Query sends a 0x8N status query and waits for the matching 32-byte reply.
func (c *Client) Query(cmd byte, st *State) error {
	c.dev.Drain()
	if err := c.SendFeature([8]byte{cmd}); err != nil {
		return err
	}
	deadline := time.Now().Add(450 * time.Millisecond)
	for time.Now().Before(deadline) {
		rem := time.Until(deadline)
		if rem <= 0 {
			break
		}
		pkt, err := c.dev.Read(rem)
		if err != nil {
			return err
		}
		if pkt == nil {
			break
		}
		if got, ok := DecodeReply(pkt, st); ok && got == cmd {
			return nil
		}
	}
	return fmt.Errorf("timed out waiting for 0x%02x reply", cmd)
}

// ReadAll queries polling rate, LED, DPI, and sleep timer from the mouse.
func (c *Client) ReadAll() (State, error) {
	var st State
	for _, cmd := range []byte{CmdGetPoll, CmdGetLED, CmdGetDPI, CmdGetSleep} {
		if err := c.Query(cmd, &st); err != nil {
			return st, err
		}
	}
	return st, nil
}

// ReadEvent waits up to timeout for an unsolicited vendor report (e.g. hardware DPI button press).
func (c *Client) ReadEvent(timeout time.Duration, st *State) (byte, bool, error) {
	pkt, err := c.dev.Read(timeout)
	if err != nil || pkt == nil {
		return 0, false, err
	}
	cmd, ok := DecodeReply(pkt, st)
	return cmd, ok, nil
}

// SetPoll writes the polling rate (125, 250, 500, or 1000 Hz).
func (c *Client) SetPoll(hz int) error {
	cmd, err := EncodePoll(hz)
	if err != nil {
		return err
	}
	return c.SendFeature(cmd)
}

// SetLED writes brightness (0..4) and breathing speed (0..3).
func (c *Client) SetLED(bright, breath int) error {
	cmd, err := EncodeLED(bright, breath)
	if err != nil {
		return err
	}
	return c.SendFeature(cmd)
}

// SetDPI writes active DPI stage (1..3) and three 1-indexed presets (1..8).
func (c *Client) SetDPI(stage int, presets [3]int) error {
	cmd, err := EncodeDPI(stage, presets)
	if err != nil {
		return err
	}
	return c.SendFeature(cmd)
}

// SetSleep writes the backlight sleep timer byte (0 disables).
func (c *Client) SetSleep(val int) error {
	cmd, err := EncodeSleep(val)
	if err != nil {
		return err
	}
	return c.SendFeature(cmd)
}
