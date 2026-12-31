# Pickup helpers

From the repository root, build the browserless guest and run both scenarios.

```sh
tar -cf /tmp/pinball-pickups.tar -C examples/helpers app.py provision start
pinball guest build --root examples/helpers --payload /tmp/pinball-pickups.tar --browser none
pinball run --root examples/helpers
```

The branch action creates a pickup through the service and records its ID
in a private guest file. Each test restores the ready pickup into its own
clone, uses the recorded ID to complete or cancel it, and checks the result
through the service's read API.
