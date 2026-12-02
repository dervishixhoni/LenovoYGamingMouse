package mouse

import "testing"

func TestEncodePoll(t *testing.T) {
	cases := []struct {
		hz   int
		want byte
	}{
		{1000, 1},
		{500, 2},
		{250, 3},
		{125, 4},
	}
	for _, tc := range cases {
		cmd, err := EncodePoll(tc.hz)
		if err != nil {
			t.Fatalf("EncodePoll(%d) error: %v", tc.hz, err)
		}
		if cmd[0] != CmdSetPoll || cmd[1] != tc.want {
			t.Fatalf("EncodePoll(%d) = %x, want [%x %x ...]", tc.hz, cmd, CmdSetPoll, tc.want)
		}
		if PollByteToHz(tc.want) != tc.hz {
			t.Fatalf("PollByteToHz(%d) mismatch", tc.want)
		}
	}
	if _, err := EncodePoll(333); err == nil {
		t.Fatal("expected error for unsupported rate 333")
	}
}

func TestEncodeLED(t *testing.T) {
	cmd, err := EncodeLED(4, 2)
	if err != nil {
		t.Fatalf("EncodeLED failed: %v", err)
	}
	if cmd != ([8]byte{0x02, 4, 2}) {
		t.Fatalf("unexpected LED cmd: %x", cmd)
	}
	if _, err := EncodeLED(5, 0); err == nil {
		t.Fatal("expected error for brightness=5")
	}
	if _, err := EncodeLED(1, 4); err == nil {
		t.Fatal("expected error for breath=4")
	}
}

func TestEncodeDPIAndParse(t *testing.T) {
	s1, err := ParseDPIStep(400)
	if err != nil || s1 != 1 {
		t.Fatalf("ParseDPIStep(400) = %d, %v", s1, err)
	}
	s3, err := ParseDPIStep(8)
	if err != nil || s3 != 8 {
		t.Fatalf("ParseDPIStep(8) = %d, %v", s3, err)
	}
	cmd, err := EncodeDPI(3, [3]int{5, 6, 8})
	if err != nil {
		t.Fatalf("EncodeDPI failed: %v", err)
	}
	if cmd != ([8]byte{0x03, 3, 5, 6, 8}) {
		t.Fatalf("unexpected DPI cmd: %x", cmd)
	}
	if _, err := EncodeDPI(1, [3]int{0, 5, 8}); err == nil {
		t.Fatal("expected error for 0 DPI index")
	}
}

func TestDecodeReply(t *testing.T) {
	var st State
	replies := [][]byte{
		{0x81, 0x02, 0, 0, 0},
		{0x82, 0x04, 0x02, 0, 0},
		{0x83, 0x03, 0x05, 0x06, 0x08},
		{0x85, 0x01, 0, 0, 0},
	}
	for _, r := range replies {
		if _, ok := DecodeReply(r, &st); !ok {
			t.Fatalf("DecodeReply failed on %x", r)
		}
	}
	if st.PollHz != 500 || st.Bright != 4 || st.Breath != 2 || st.BreathMode != "slow" ||
		st.DPIStage != 3 || st.DPIPresets != ([3]int{5, 6, 8}) || st.DPIValues != ([3]int{2400, 3600, 8200}) ||
		st.Sleep != 1 {
		t.Fatalf("unexpected decoded state: %+v", st)
	}
}
