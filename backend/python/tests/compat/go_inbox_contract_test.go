// Injected into the real Go consumer package with go test -overlay.
// The original Go checkout is never edited by the Python test.
package kafkacontroller

import (
	"encoding/json"
	"os"
	"testing"

	kafkadto "orchestrator-service/internal/dto/kafka"
)

func TestPythonWorkerContract(t *testing.T) {
	content, err := os.ReadFile(os.Getenv("PYTHON_WORKER_EVENT_FIXTURE"))
	if err != nil {
		t.Fatal(err)
	}
	var events []json.RawMessage
	if err := json.Unmarshal(content, &events); err != nil {
		t.Fatal(err)
	}
	if len(events) == 0 {
		t.Fatal("Python did not produce any events")
	}
	for index, raw := range events {
		var message kafkadto.InboxMessage
		if err := json.Unmarshal(raw, &message); err != nil {
			t.Fatalf("event %d cannot decode into the real Go DTO: %v", index, err)
		}
		if err := validateInboxMessage(&message); err != nil {
			t.Fatalf("event %d rejected by the real Go validator: %v", index, err)
		}
	}
}
