// The narration, one entry per scene. `npm run narration` turns each line into
// public/audio/<id>.wav with macOS `say` and writes the clip lengths to src/durations.json.
// To use a human voice instead, drop a recording at public/audio/<id>.wav (keep the file name)
// and re-run only `npm run render`.
export const script = [
  {
    id: "intro",
    text: "Research code is a monster. Half-finished scripts, dead download links, missing dependencies, and results nobody can reproduce. Paperstein is the doctor that stitches it back to life.",
  },
  {
    id: "problem",
    text: "You find a great paper, and clone its repository. The data link is dead. The requirements file is missing. There is no entry point. Hours later, you are still not sure whether the paper's numbers are real.",
  },
  {
    id: "pipeline",
    text: "Paperstein automates the rescue. You submit a paper. An autonomous coding agent reads it, forks the repository into our organization, fixes the code, and runs the paper's experiments on a Slurm cluster. Then it decides, for each experiment, whether it reproduced.",
  },
  {
    id: "result",
    text: "Take fastText. Upstream's dataset links were dead. The agent found a working mirror, wrote a reproduction script, and recorded the paper's own numbers next to its results. Unigram: ninety one point five in the paper, ninety one point five here. It's alive!",
  },
  {
    id: "kiro",
    text: "Kiro built Paperstein, and Kiro runs it. Specs written in E A R S form came first, and each task became one pull request. Steering files set the stack and the rules. A hook blocks any command that tries to bypass branch protection. Sub-agents built independent changes in parallel.",
  },
  {
    id: "engine",
    text: "And Kiro is the engine. For every project, the backend launches the Kiro command line in headless mode, with a custom agent that reports back through an M C P server. The agent writes the analysis, declares experiments, submits runs, and writes the verdict. It never touches the database.",
  },
  {
    id: "advantages",
    text: "The result: over one hundred small pull requests, every one merged only on green C I, with one hundred percent test coverage on both sides. Specs kept the design honest. Steering kept every change in the same style. The hook kept us safe at three in the morning.",
  },
  {
    id: "outro",
    text: "Paperstein. Bring your research code back from the dead.",
  },
] as const;
