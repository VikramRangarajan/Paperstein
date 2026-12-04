import { renderVideo } from "@revideo/renderer";

await renderVideo({
  projectFile: "./src/project.ts",
  settings: {
    outFile: "paperstein.mp4",
    outDir: "./out",
    logProgress: true,
    workers: 2,
  },
});
