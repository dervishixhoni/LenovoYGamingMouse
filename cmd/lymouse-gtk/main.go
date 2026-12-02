// Command lymouse-gtk is the GTK 4 / libadwaita GUI for the Lenovo Y Gaming
// Optical Mouse (17ef:608e). It shares all device logic via internal/control.
package main

import (
	"fmt"
	"log/slog"
	"os"
	"os/exec"
	"sync/atomic"
	"time"

	"github.com/diamondburned/gotk4-adwaita/pkg/adw"
	"github.com/diamondburned/gotk4/pkg/gio/v2"
	"github.com/diamondburned/gotk4/pkg/glib/v2"
	"github.com/diamondburned/gotk4/pkg/gtk/v4"

	"github.com/dervishixhoni/LenovoYGamingMouse/internal/control"
	"github.com/dervishixhoni/LenovoYGamingMouse/internal/mouse"
	"github.com/dervishixhoni/LenovoYGamingMouse/internal/udev"
)

const appID = "io.github.dervishixhoni.LenovoYMouse"

var version = "dev"

func main() {
	if len(os.Args) == 2 && os.Args[1] == "--setup-udev" {
		if err := udev.Setup(udev.DefaultPath); err != nil {
			fmt.Fprintln(os.Stderr, "error:", err)
			os.Exit(1)
		}
		fmt.Printf("installed %s and reloaded udev\n", udev.DefaultPath)
		return
	}

	if os.Getenv("G_MESSAGES_DEBUG") == "" {
		slog.SetLogLoggerLevel(slog.LevelWarn)
	}

	app := adw.NewApplication(appID, gio.ApplicationFlagsNone)
	app.ConnectActivate(func() {
		if w := app.ActiveWindow(); w != nil {
			w.Present()
			return
		}
		newWindow(app).win.Present()
	})
	os.Exit(app.Run(os.Args))
}

type window struct {
	win    *adw.ApplicationWindow
	toasts *adw.ToastOverlay
	banner *adw.Banner
	ctrl   *control.Controller
	status mouse.Status

	onStatus   []func(mouse.Status)
	onState    []func(mouse.State)
	onBusy     []func(bool)
	collectors []func(*control.Patch)

	busy    int
	closing atomic.Bool
}

func newWindow(app *adw.Application) *window {
	w := &window{ctrl: &control.Controller{}}

	w.win = adw.NewApplicationWindow(&app.Application)
	w.win.SetTitle("Lenovo Y Mouse")
	w.win.SetDefaultSize(520, 620)
	w.win.ConnectCloseRequest(func() bool {
		w.closing.Store(true)
		w.ctrl.Close()
		return false
	})

	stack := adw.NewViewStack()
	stack.AddTitledWithIcon(newPerformancePage(w), "perf", "Performance", "input-mouse-symbolic")
	stack.AddTitledWithIcon(newLightingPage(w), "light", "Lighting", "display-brightness-symbolic")

	switcher := adw.NewViewSwitcher()
	switcher.SetStack(stack)
	switcher.SetPolicy(adw.ViewSwitcherPolicyWide)
	header := adw.NewHeaderBar()
	header.SetTitleWidget(switcher)

	w.banner = adw.NewBanner("")
	w.banner.ConnectButtonClicked(w.setupAccess)

	actionBar := w.buildActionBar()

	view := adw.NewToolbarView()
	view.AddTopBar(header)
	view.AddTopBar(w.banner)
	view.SetContent(stack)
	view.AddBottomBar(actionBar)

	w.toasts = adw.NewToastOverlay()
	w.toasts.SetChild(view)
	w.win.SetContent(w.toasts)

	w.refreshStatus()
	if w.status.Connected && w.status.Accessible {
		w.loadFromMouse(false)
	}
	glib.TimeoutSecondsAdd(2, func() bool {
		if w.closing.Load() {
			return false
		}
		w.refreshStatus()
		return true
	})

	go w.watchDPIEvents()
	return w
}

func (w *window) buildActionBar() *gtk.Box {
	bar := gtk.NewBox(gtk.OrientationHorizontal, 8)
	bar.SetMarginTop(8)
	bar.SetMarginBottom(12)
	bar.SetMarginStart(16)
	bar.SetMarginEnd(16)
	bar.SetHAlign(gtk.AlignEnd)

	refreshBtn := w.actionButton("Refresh", false)
	refreshBtn.ConnectClicked(func() {
		w.loadFromMouse(true)
	})

	applyBtn := w.actionButton("Apply", true)
	applyBtn.ConnectClicked(func() {
		w.applyToMouse()
	})

	bar.Append(refreshBtn)
	bar.Append(applyBtn)
	return bar
}

func (w *window) toast(msg string) {
	w.toasts.AddToast(adw.NewToast(msg))
}

func (w *window) refreshStatus() {
	st, _ := w.ctrl.Status()
	changed := st.Connected != w.status.Connected || st.Accessible != w.status.Accessible || st.Path != w.status.Path
	w.status = st
	switch {
	case !st.Connected:
		w.banner.SetTitle("Mouse not found: connect the Lenovo Y Gaming Optical Mouse")
		w.banner.SetButtonLabel("")
		w.banner.SetRevealed(true)
	case !st.Accessible:
		w.banner.SetTitle("No permission to access hidraw interface")
		w.banner.SetButtonLabel("Set Up Access")
		w.banner.SetRevealed(true)
	default:
		w.banner.SetRevealed(false)
	}
	if changed {
		for _, f := range w.onStatus {
			f(st)
		}
		if st.Connected && st.Accessible && w.busy == 0 {
			w.loadFromMouse(false)
		}
	}
}

func (w *window) loadFromMouse(notify bool) {
	var st mouse.State
	w.run(func() error {
		var err error
		st, err = w.ctrl.ReadAll()
		return err
	}, func(err error) {
		if err != nil {
			w.toast("Read failed: " + err.Error())
			return
		}
		for _, f := range w.onState {
			f(st)
		}
		if notify {
			w.toast("Loaded settings from mouse")
		}
	})
}

func (w *window) applyToMouse() {
	var p control.Patch
	for _, collect := range w.collectors {
		collect(&p)
	}
	var st mouse.State
	w.run(func() error {
		var err error
		st, err = w.ctrl.Apply(p)
		return err
	}, func(err error) {
		if err != nil {
			w.toast("Apply failed: " + err.Error())
			return
		}
		for _, f := range w.onState {
			f(st)
		}
		w.toast("Applied settings to mouse")
	})
}

func (w *window) watchDPIEvents() {
	for !w.closing.Load() {
		if !w.status.Connected || !w.status.Accessible || w.busy > 0 {
			time.Sleep(250 * time.Millisecond)
			continue
		}
		st, ok, err := w.ctrl.PollDPI(120 * time.Millisecond)
		if err != nil || !ok {
			time.Sleep(150 * time.Millisecond)
			continue
		}
		captured := st
		glib.IdleAdd(func() {
			if w.closing.Load() {
				return
			}
			for _, f := range w.onState {
				f(captured)
			}
		})
	}
}

func (w *window) ready() bool {
	return w.status.Connected && w.status.Accessible && w.busy == 0
}

func (w *window) run(op func() error, done func(error)) {
	w.setBusy(+1)
	go func() {
		err := op()
		glib.IdleAdd(func() {
			w.setBusy(-1)
			done(err)
		})
	}()
}

func (w *window) setBusy(delta int) {
	w.busy += delta
	for _, f := range w.onBusy {
		f(w.busy > 0)
	}
}

func (w *window) actionButton(label string, primary bool) *gtk.Button {
	b := gtk.NewButtonWithLabel(label)
	if primary {
		b.AddCSSClass("suggested-action")
	}
	update := func() { b.SetSensitive(w.ready()) }
	update()
	w.onStatus = append(w.onStatus, func(mouse.Status) { update() })
	w.onBusy = append(w.onBusy, func(bool) { update() })
	return b
}

func (w *window) setupAccess() {
	exe, err := os.Executable()
	if err != nil {
		w.toast("Cannot locate binary: " + err.Error())
		return
	}
	w.run(func() error {
		out, err := exec.Command("pkexec", exe, "--setup-udev").CombinedOutput()
		if err != nil {
			return fmt.Errorf("%v: %s", err, out)
		}
		return nil
	}, func(err error) {
		if err != nil {
			w.toast("Setup failed: " + err.Error())
			return
		}
		w.refreshStatus()
		w.toast("Access configured")
	})
}
