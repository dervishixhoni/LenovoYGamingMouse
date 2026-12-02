// Package mouse implements the USB HID protocol and hidraw transport for
// the Lenovo Y Gaming Optical Mouse (17ef:608e).
package mouse

import (
	"fmt"
	"strings"
	"time"
)

// Device USB identifiers and interface constants.
const (
	VID             uint16 = 0x17EF
	PID             uint16 = 0x608E
	VendorInterface        = 1
	SettleDelay            = 300 * time.Millisecond
)

// Feature command bytes and query command bytes.
const (
	CmdSetPoll  byte = 0x01
	CmdSetLED   byte = 0x02
	CmdSetDPI   byte = 0x03
	CmdSetSleep byte = 0x05

	CmdGetPoll  byte = 0x81
	CmdGetLED   byte = 0x82
	CmdGetDPI   byte = 0x83
	CmdGetSleep byte = 0x85
)

// PollingRates lists supported polling rates in Hz.
var PollingRates = []int{125, 250, 500, 1000}

// DPIValues lists the 8 supported DPI steps (1-indexed on the wire: 1..8).
var DPIValues = []int{400, 800, 1200, 1800, 2400, 3600, 4800, 8200}

// BreathModes lists LED breathing modes (wire values 0..3).
var BreathModes = []string{"static", "fast", "slow", "very-slow"}

// State holds the mouse hardware configuration stored in onboard memory.
type State struct {
	PollHz     int    `json:"poll_hz"`
	PollRaw    byte   `json:"poll_raw"`
	Bright     int    `json:"bright"`
	Breath     int    `json:"breath"`
	BreathMode string `json:"breath_mode"`
	DPIStage   int    `json:"dpi_stage"`
	DPIPresets [3]int `json:"dpi_presets"` // 1-indexed (1..8)
	DPIValues  [3]int `json:"dpi_values"`  // DPI in counts per inch
	Sleep      int    `json:"sleep"`
}

// PollHzToByte converts a polling rate in Hz to its wire byte (1..4).
func PollHzToByte(hz int) (byte, error) {
	switch hz {
	case 1000:
		return 1, nil
	case 500:
		return 2, nil
	case 250:
		return 3, nil
	case 125:
		return 4, nil
	default:
		return 0, fmt.Errorf("invalid polling rate %d (supported: 125, 250, 500, 1000)", hz)
	}
}

// PollByteToHz converts a wire polling byte (1..4) to Hz.
func PollByteToHz(b byte) int {
	switch b {
	case 1:
		return 1000
	case 2:
		return 500
	case 3:
		return 250
	case 4:
		return 125
	default:
		return 0
	}
}

// ParseBreath parses a breathing mode by name ("static", "fast", "slow", "very-slow")
// or numeric string ("0".."3").
func ParseBreath(s string) (int, error) {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "0", "static", "off":
		return 0, nil
	case "1", "fast":
		return 1, nil
	case "2", "slow":
		return 2, nil
	case "3", "very-slow", "veryslow", "really-slow":
		return 3, nil
	default:
		return 0, fmt.Errorf("invalid breath mode %q (supported: static, fast, slow, very-slow, or 0..3)", s)
	}
}

// DPIIndexToValue returns the DPI value for a 1-based preset index (1..8).
func DPIIndexToValue(idx int) int {
	if idx < 1 || idx > len(DPIValues) {
		return 0
	}
	return DPIValues[idx-1]
}

// ParseDPIStep parses either a 1-based index (1..8) or a literal DPI value (400..8200).
func ParseDPIStep(v int) (int, error) {
	if v >= 1 && v <= len(DPIValues) {
		return v, nil
	}
	for i, dpi := range DPIValues {
		if dpi == v {
			return i + 1, nil
		}
	}
	return 0, fmt.Errorf("invalid DPI step %d (use index 1..8 or value from %v)", v, DPIValues)
}

// EncodePoll builds the 8-byte polling rate command.
func EncodePoll(hz int) ([8]byte, error) {
	b, err := PollHzToByte(hz)
	if err != nil {
		return [8]byte{}, err
	}
	return [8]byte{CmdSetPoll, b}, nil
}

// EncodeLED builds the 8-byte LED brightness/breathing command.
func EncodeLED(bright, breath int) ([8]byte, error) {
	if bright < 0 || bright > 4 {
		return [8]byte{}, fmt.Errorf("brightness %d out of range (0..4)", bright)
	}
	if breath < 0 || breath > 3 {
		return [8]byte{}, fmt.Errorf("breath mode %d out of range (0..3)", breath)
	}
	return [8]byte{CmdSetLED, byte(bright), byte(breath)}, nil
}

// EncodeDPI builds the 8-byte DPI stage + 3 presets command.
func EncodeDPI(stage int, presets [3]int) ([8]byte, error) {
	if stage < 1 || stage > 3 {
		return [8]byte{}, fmt.Errorf("active DPI stage %d out of range (1..3)", stage)
	}
	for i, p := range presets {
		if p < 1 || p > len(DPIValues) {
			return [8]byte{}, fmt.Errorf("DPI preset %d value %d out of range (1..8)", i+1, p)
		}
	}
	return [8]byte{CmdSetDPI, byte(stage), byte(presets[0]), byte(presets[1]), byte(presets[2])}, nil
}

// EncodeSleep builds the 8-byte backlight sleep timer command.
func EncodeSleep(val int) ([8]byte, error) {
	if val < 0 || val > 255 {
		return [8]byte{}, fmt.Errorf("sleep value %d out of range (0..255)", val)
	}
	return [8]byte{CmdSetSleep, byte(val)}, nil
}

// WrapFeature formats an 8-byte command into the 9-byte buffer expected by HIDIOCSFEATURE (report ID 0).
func WrapFeature(cmd [8]byte) []byte {
	buf := make([]byte, 9)
	copy(buf[1:], cmd[:])
	return buf
}

// DecodeReply parses a 32-byte vendor Input report into st and returns the reply command byte.
func DecodeReply(pkt []byte, st *State) (byte, bool) {
	if len(pkt) < 5 {
		return 0, false
	}
	switch pkt[0] {
	case CmdGetPoll:
		st.PollRaw = pkt[1]
		st.PollHz = PollByteToHz(pkt[1])
		return CmdGetPoll, true
	case CmdGetLED:
		st.Bright = int(pkt[1])
		st.Breath = int(pkt[2])
		if st.Breath >= 0 && st.Breath < len(BreathModes) {
			st.BreathMode = BreathModes[st.Breath]
		}
		return CmdGetLED, true
	case CmdGetDPI:
		st.DPIStage = int(pkt[1])
		st.DPIPresets = [3]int{int(pkt[2]), int(pkt[3]), int(pkt[4])}
		st.DPIValues = [3]int{
			DPIIndexToValue(st.DPIPresets[0]),
			DPIIndexToValue(st.DPIPresets[1]),
			DPIIndexToValue(st.DPIPresets[2]),
		}
		return CmdGetDPI, true
	case CmdGetSleep:
		st.Sleep = int(pkt[1])
		return CmdGetSleep, true
	default:
		return pkt[0], false
	}
}
