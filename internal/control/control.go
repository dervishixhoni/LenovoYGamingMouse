// Package control coordinates thread-safe mouse operations and live DPI
// event watching for the CLI and GTK GUI.
package control

import (
	"sync"
	"time"

	"github.com/dervishixhoni/LenovoYGamingMouse/internal/mouse"
)

// Patch specifies optional fields to update on the mouse. Nil fields keep their
// current hardware values.
type Patch struct {
	PollHz     *int
	Bright     *int
	Breath     *int
	DPIStage   *int
	DPIPresets *[3]int
	Sleep      *int
}

// Controller serializes access to the mouse interface 1 hidraw device.
type Controller struct {
	mu     sync.Mutex
	client *mouse.Client
}

// Close releases any open mouse handle.
func (c *Controller) Close() {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.client != nil {
		_ = c.client.Close()
		c.client = nil
	}
}

func (c *Controller) ensureOpen() (*mouse.Client, error) {
	if c.client != nil {
		return c.client, nil
	}
	cl, err := mouse.Open()
	if err != nil {
		return nil, err
	}
	c.client = cl
	return cl, nil
}

func (c *Controller) resetOnError(err error) {
	if err != nil && c.client != nil {
		_ = c.client.Close()
		c.client = nil
	}
}

// Status probes USB presence and hidraw permissions.
func (c *Controller) Status() (mouse.Status, error) {
	return mouse.Probe()
}

// ReadAll reads the full current hardware state.
func (c *Controller) ReadAll() (mouse.State, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	cl, err := c.ensureOpen()
	if err != nil {
		return mouse.State{}, err
	}
	st, err := cl.ReadAll()
	c.resetOnError(err)
	return st, err
}

// Apply writes only the non-nil fields in p, waits SettleDelay, and returns
// the verified readback state.
func (c *Controller) Apply(p Patch) (mouse.State, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	cl, err := c.ensureOpen()
	if err != nil {
		return mouse.State{}, err
	}

	needLED := p.Bright != nil || p.Breath != nil
	needDPI := p.DPIStage != nil || p.DPIPresets != nil

	var cur mouse.State
	if needLED {
		if err := cl.Query(mouse.CmdGetLED, &cur); err != nil {
			c.resetOnError(err)
			return mouse.State{}, err
		}
	}
	if needDPI {
		if err := cl.Query(mouse.CmdGetDPI, &cur); err != nil {
			c.resetOnError(err)
			return mouse.State{}, err
		}
	}

	wrote := false
	gap := func() {
		if wrote {
			time.Sleep(100 * time.Millisecond)
		}
	}

	if p.PollHz != nil {
		if err := cl.SetPoll(*p.PollHz); err != nil {
			c.resetOnError(err)
			return mouse.State{}, err
		}
		wrote = true
	}
	if needLED {
		gap()
		bright := cur.Bright
		if p.Bright != nil {
			bright = *p.Bright
		}
		breath := cur.Breath
		if p.Breath != nil {
			breath = *p.Breath
		}
		if err := cl.SetLED(bright, breath); err != nil {
			c.resetOnError(err)
			return mouse.State{}, err
		}
		wrote = true
	}
	if needDPI {
		gap()
		stage := cur.DPIStage
		if p.DPIStage != nil {
			stage = *p.DPIStage
		}
		presets := cur.DPIPresets
		if p.DPIPresets != nil {
			presets = *p.DPIPresets
		}
		if err := cl.SetDPI(stage, presets); err != nil {
			c.resetOnError(err)
			return mouse.State{}, err
		}
		wrote = true
	}
	if p.Sleep != nil {
		gap()
		if err := cl.SetSleep(*p.Sleep); err != nil {
			c.resetOnError(err)
			return mouse.State{}, err
		}
		wrote = true
	}

	if wrote {
		time.Sleep(mouse.SettleDelay)
	}
	st, err := cl.ReadAll()
	c.resetOnError(err)
	return st, err
}

// PollDPI checks briefly for an unsolicited 0x83 report (physical DPI button).
// Returns (state, true, nil) when a DPI change arrived.
func (c *Controller) PollDPI(timeout time.Duration) (mouse.State, bool, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	cl, err := c.ensureOpen()
	if err != nil {
		return mouse.State{}, false, err
	}
	var st mouse.State
	cmd, ok, err := cl.ReadEvent(timeout, &st)
	c.resetOnError(err)
	if err != nil || !ok || cmd != mouse.CmdGetDPI {
		return mouse.State{}, false, err
	}
	return st, true, nil
}
