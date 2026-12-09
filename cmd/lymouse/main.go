// Command lymouse is the CLI for configuring the Lenovo Y Gaming Optical Mouse
// (USB 17ef:608e) over Linux hidraw.
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/dervishixhoni/LenovoYGamingMouse/internal/control"
	"github.com/dervishixhoni/LenovoYGamingMouse/internal/mouse"
	"github.com/dervishixhoni/LenovoYGamingMouse/internal/udev"
)

var version = "dev"

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}
	sub := os.Args[1]
	args := os.Args[2:]

	var err error
	switch sub {
	case "status":
		err = cmdStatus(args)
	case "get":
		err = cmdGet(args)
	case "set":
		err = cmdSet(args)
	case "watch":
		err = cmdWatch(args)
	case "setup-udev":
		err = cmdSetupUdev(args)
	case "version", "--version", "-v":
		fmt.Printf("lymouse %s\n", version)
		return
	case "-h", "--help", "help":
		usage()
		return
	default:
		usage()
		err = fmt.Errorf("unknown command %q", sub)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintf(os.Stderr, `lymouse - Lenovo Y Gaming Optical Mouse (17ef:608e) CLI

Usage:
  lymouse status [--json]
  lymouse get [--json]
  lymouse set [--poll 125|250|500|1000] [--bright 0..4] [--breath static|fast|slow|very-slow|0..3]
              [--dpi-stage 1..3] [--dpi-presets S1,S2,S3] [--sleep 0..255] [--json]
  lymouse watch
  lymouse setup-udev
  lymouse version
`)
}

func cmdStatus(args []string) error {
	fs := flag.NewFlagSet("status", flag.ContinueOnError)
	asJSON := fs.Bool("json", false, "output JSON")
	if err := fs.Parse(args); err != nil {
		return err
	}
	ctrl := &control.Controller{}
	st, err := ctrl.Status()
	if err != nil {
		return err
	}
	if *asJSON {
		return writeJSON(st)
	}
	fmt.Printf("connected=%t accessible=%t path=%s product=%q\n", st.Connected, st.Accessible, st.Path, st.Product)
	if st.Connected && !st.Accessible {
		fmt.Println("hint: run 'sudo lymouse setup-udev' to grant user hidraw access")
	}
	return nil
}

func cmdGet(args []string) error {
	fs := flag.NewFlagSet("get", flag.ContinueOnError)
	asJSON := fs.Bool("json", false, "output JSON")
	if err := fs.Parse(args); err != nil {
		return err
	}
	ctrl := &control.Controller{}
	defer ctrl.Close()
	st, err := ctrl.ReadAll()
	if err != nil {
		return err
	}
	if *asJSON {
		return writeJSON(st)
	}
	printState(st)
	return nil
}

func cmdSet(args []string) error {
	fs := flag.NewFlagSet("set", flag.ContinueOnError)
	poll := fs.Int("poll", -1, "polling rate in Hz (125, 250, 500, 1000)")
	bright := fs.Int("bright", -1, "Y-logo LED brightness (0=off..4=max)")
	breath := fs.String("breath", "", "LED breathing mode (static, fast, slow, very-slow, or 0..3)")
	dpiStage := fs.Int("dpi-stage", -1, "active DPI stage (1..3)")
	dpiPresets := fs.String("dpi-presets", "", "3 comma-separated DPI presets (indices 1..8 or DPI values 400..8200)")
	sleep := fs.Int("sleep", -1, "backlight sleep timer byte (0=disabled)")
	asJSON := fs.Bool("json", false, "output JSON")
	if err := fs.Parse(args); err != nil {
		return err
	}

	var p control.Patch
	if *poll != -1 {
		if _, err := mouse.PollHzToByte(*poll); err != nil {
			return err
		}
		p.PollHz = poll
	}
	if *bright != -1 {
		if *bright < 0 || *bright > 4 {
			return fmt.Errorf("brightness %d out of range (0..4)", *bright)
		}
		p.Bright = bright
	}
	if *breath != "" {
		v, err := mouse.ParseBreath(*breath)
		if err != nil {
			return err
		}
		p.Breath = &v
	}
	if *dpiStage != -1 {
		if *dpiStage < 1 || *dpiStage > 3 {
			return fmt.Errorf("dpi-stage %d out of range (1..3)", *dpiStage)
		}
		p.DPIStage = dpiStage
	}
	if *dpiPresets != "" {
		arr, err := parsePresets(*dpiPresets)
		if err != nil {
			return err
		}
		p.DPIPresets = &arr
	}
	if *sleep != -1 {
		if *sleep < 0 || *sleep > 255 {
			return fmt.Errorf("sleep %d out of range (0..255)", *sleep)
		}
		p.Sleep = sleep
	}

	if p.PollHz == nil && p.Bright == nil && p.Breath == nil && p.DPIStage == nil && p.DPIPresets == nil && p.Sleep == nil {
		return errors.New("no settings specified; see 'lymouse --help'")
	}

	ctrl := &control.Controller{}
	defer ctrl.Close()
	st, err := ctrl.Apply(p)
	if err != nil {
		return err
	}
	if *asJSON {
		return writeJSON(st)
	}
	printState(st)
	return nil
}

func cmdWatch(args []string) error {
	fs := flag.NewFlagSet("watch", flag.ContinueOnError)
	if err := fs.Parse(args); err != nil {
		return err
	}
	cl, err := mouse.Open()
	if err != nil {
		return err
	}
	defer cl.Close()

	fmt.Printf("watching %s for hardware DPI button events (Ctrl-C to stop)...\n", cl.Info.Path)
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)

	for {
		select {
		case <-sig:
			return nil
		default:
			var st mouse.State
			cmd, ok, err := cl.ReadEvent(200*time.Millisecond, &st)
			if err != nil {
				return err
			}
			if ok && cmd == mouse.CmdGetDPI {
				active := 0
				if st.DPIStage >= 1 && st.DPIStage <= len(st.DPIValues) {
					active = st.DPIValues[st.DPIStage-1]
				}
				fmt.Printf("dpi-change: stage=%d active=%d DPI presets=[%d, %d, %d]\n",
					st.DPIStage, active, st.DPIValues[0], st.DPIValues[1], st.DPIValues[2])
			}
		}
	}
}

func cmdSetupUdev(args []string) error {
	fs := flag.NewFlagSet("setup-udev", flag.ContinueOnError)
	if err := fs.Parse(args); err != nil {
		return err
	}
	if err := udev.Setup(udev.DefaultPath); err != nil {
		return err
	}
	fmt.Printf("installed %s and reloaded udev rules\n", udev.DefaultPath)
	return nil
}

func parsePresets(raw string) ([3]int, error) {
	var out [3]int
	parts := strings.Split(raw, ",")
	if len(parts) != 3 {
		return out, fmt.Errorf("expected 3 comma-separated presets, got %q", raw)
	}
	for i, part := range parts {
		n, err := strconv.Atoi(strings.TrimSpace(part))
		if err != nil {
			return out, fmt.Errorf("invalid DPI preset %q: %w", part, err)
		}
		idx, err := mouse.ParseDPIStep(n)
		if err != nil {
			return out, err
		}
		out[i] = idx
	}
	return out, nil
}

func printState(st mouse.State) {
	fmt.Printf("poll:  %d Hz (0x%02x)\n", st.PollHz, st.PollRaw)
	fmt.Printf("led:   bright=%d breath=%d (%s)\n", st.Bright, st.Breath, st.BreathMode)
	fmt.Printf("dpi:   stage=%d presets=[%d(%d), %d(%d), %d(%d)]\n",
		st.DPIStage,
		st.DPIPresets[0], st.DPIValues[0],
		st.DPIPresets[1], st.DPIValues[1],
		st.DPIPresets[2], st.DPIValues[2],
	)
	fmt.Printf("sleep: %d\n", st.Sleep)
}

func writeJSON(v any) error {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}
