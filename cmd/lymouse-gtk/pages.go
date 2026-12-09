package main

import (
	"fmt"

	"github.com/diamondburned/gotk4-adwaita/pkg/adw"
	"github.com/diamondburned/gotk4/pkg/gtk/v4"

	"github.com/dervishixhoni/LenovoYGamingMouse/internal/control"
	"github.com/dervishixhoni/LenovoYGamingMouse/internal/mouse"
)

func newPerformancePage(w *window) gtk.Widgetter {
	page := adw.NewPreferencesPage()

	devGroup := adw.NewPreferencesGroup()
	devGroup.SetTitle("Device")
	devRow := adw.NewActionRow()
	devRow.SetTitle("Lenovo Y Gaming Optical Mouse")
	devRow.SetSubtitle("Not connected")
	devGroup.Add(devRow)

	w.onStatus = append(w.onStatus, func(st mouse.Status) {
		switch {
		case !st.Connected:
			devRow.SetSubtitle("Not connected")
		case !st.Accessible:
			devRow.SetSubtitle(fmt.Sprintf("%s (permission required)", st.Path))
		default:
			devRow.SetSubtitle(fmt.Sprintf("%s (interface 1)", st.Path))
		}
	})
	page.Add(devGroup)

	pollGroup := adw.NewPreferencesGroup()
	pollGroup.SetTitle("USB Polling Rate")
	pollRow := adw.NewComboRow()
	pollRow.SetTitle("Report Rate")
	pollLabels := make([]string, len(mouse.PollingRates))
	for i, hz := range mouse.PollingRates {
		pollLabels[i] = fmt.Sprintf("%d Hz", hz)
	}
	pollRow.SetModel(gtk.NewStringList(pollLabels))
	pollRow.SetSelected(2) // 500 Hz default
	pollGroup.Add(pollRow)
	page.Add(pollGroup)

	dpiGroup := adw.NewPreferencesGroup()
	dpiGroup.SetTitle("DPI Stages")
	dpiGroup.SetDescription("Pressing the physical DPI button on the mouse updates the active stage live.")

	stageRow := adw.NewComboRow()
	stageRow.SetTitle("Active Stage")
	stageRow.SetModel(gtk.NewStringList([]string{"Stage 1", "Stage 2", "Stage 3"}))
	stageRow.SetSelected(0)
	dpiGroup.Add(stageRow)

	dpiLabels := make([]string, len(mouse.DPIValues))
	for i, d := range mouse.DPIValues {
		dpiLabels[i] = fmt.Sprintf("%d DPI", d)
	}
	var presetRows [3]*adw.ComboRow
	for i := range presetRows {
		r := adw.NewComboRow()
		r.SetTitle(fmt.Sprintf("Stage %d Preset", i+1))
		r.SetModel(gtk.NewStringList(dpiLabels))
		r.SetSelected(uint(4 + i)) // 2400, 3600, 4800 fallback
		dpiGroup.Add(r)
		presetRows[i] = r
	}
	page.Add(dpiGroup)

	showDPI := func(st mouse.State) {
		if st.DPIStage >= 1 && st.DPIStage <= 3 {
			stageRow.SetSelected(uint(st.DPIStage - 1))
		}
		for i := range presetRows {
			if st.DPIPresets[i] >= 1 && st.DPIPresets[i] <= len(mouse.DPIValues) {
				presetRows[i].SetSelected(uint(st.DPIPresets[i] - 1))
			}
		}
	}
	w.onDPI = append(w.onDPI, showDPI)
	w.onState = append(w.onState, func(st mouse.State) {
		for i, hz := range mouse.PollingRates {
			if st.PollHz == hz {
				pollRow.SetSelected(uint(i))
				break
			}
		}
		showDPI(st)
	})

	w.collectors = append(w.collectors, func(p *control.Patch) {
		hz := mouse.PollingRates[pollRow.Selected()]
		stage := int(stageRow.Selected()) + 1
		presets := [3]int{
			int(presetRows[0].Selected()) + 1,
			int(presetRows[1].Selected()) + 1,
			int(presetRows[2].Selected()) + 1,
		}
		p.PollHz = &hz
		p.DPIStage = &stage
		p.DPIPresets = &presets
	})

	return page
}

func newLightingPage(w *window) gtk.Widgetter {
	page := adw.NewPreferencesPage()

	ledGroup := adw.NewPreferencesGroup()
	ledGroup.SetTitle("Y-Logo Backlight")
	ledGroup.SetDescription("Settings persist in onboard mouse memory.")

	brightRow := adw.NewSpinRowWithRange(0, 4, 1)
	brightRow.SetTitle("Brightness")
	brightRow.SetSubtitle("0 turns the LED off; 4 is maximum")
	brightRow.SetValue(4)
	ledGroup.Add(brightRow)

	breathRow := adw.NewComboRow()
	breathRow.SetTitle("Breathing Effect")
	breathRow.SetModel(gtk.NewStringList([]string{"Static (Off)", "Fast", "Slow", "Very Slow"}))
	breathRow.SetSelected(2)
	ledGroup.Add(breathRow)
	page.Add(ledGroup)

	sleepGroup := adw.NewPreferencesGroup()
	sleepGroup.SetTitle("Power Saving")
	sleepRow := adw.NewSpinRowWithRange(0, 255, 1)
	sleepRow.SetTitle("Backlight Sleep Timer")
	sleepRow.SetSubtitle("0 disables sleep; non-zero sets firmware sleep value")
	sleepRow.SetValue(1)
	sleepGroup.Add(sleepRow)
	page.Add(sleepGroup)

	w.onState = append(w.onState, func(st mouse.State) {
		brightRow.SetValue(float64(st.Bright))
		if st.Breath >= 0 && st.Breath <= 3 {
			breathRow.SetSelected(uint(st.Breath))
		}
		sleepRow.SetValue(float64(st.Sleep))
	})

	w.collectors = append(w.collectors, func(p *control.Patch) {
		b := int(brightRow.Value())
		br := int(breathRow.Selected())
		sl := int(sleepRow.Value())
		p.Bright = &b
		p.Breath = &br
		p.Sleep = &sl
	})

	return page
}
