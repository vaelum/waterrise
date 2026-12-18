function Badge({ label }) {
  return <span id="badge" className="badge">{label}</span>;
}

export function App() {
  return (
    <main id="main">
      <h1 id="title">Buckets</h1>
      <Badge label="Mounted" />
      <p id="lorem">
        Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod
        tempor incididunt ut labore et dolore magna aliqua.
      </p>
      <BucketArt />
    </main>
  );
}

// imported last so the lines above keep their numbers (tests/test_vite_plugin.py)
import { BucketArt } from "./BucketArt.jsx";
