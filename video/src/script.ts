// The narration, one entry per scene; the subtitles show this text. `npm run narration`
// turns each line into public/audio/<id>.wav with macOS `say` (only where no clip exists)
// and writes the clip lengths to src/durations.json. For a human voice-over, record each
// line, run `npm run narration -- --import <folder>` (files named <id>.<ext>), then render.
import results from "./results.json";
import stats from "./stats.json";

const papers = results.papers.length;
const experiments = results.papers.reduce((n, r) => n + r.total, 0);
const reproduced = results.papers.reduce((n, r) => n + r.reproduced, 0);
// Round down so "over N" stays true as more pull requests merge.
const prFloor = Math.floor(stats.pullRequests / 10) * 10;

export const script = [
  {
    id: "intro",
    text: "Research code is a monster: scripts stitched together that only half work. Paperstein is the doctor that brings it back to life.",
  },
  {
    id: "problem",
    text: "You find a great paper and clone its repository. The data link is dead. The requirements file is missing. There is no entry point. Hours later, you still don't know if the paper's numbers are real.",
  },
  {
    id: "pipeline",
    text: "Paperstein automates the rescue. You submit a paper. An autonomous Kiro agent reads it, forks the repository, fixes the code, and runs the paper's experiments on a Slurm cluster. Then it decides, for each experiment, whether it reproduced.",
  },
  {
    id: "demo",
    text: "Here is the lab. The home feed lists every public reproduction. A project page shows the agent's fixes, and the paper's numbers next to the original code and the fixed code. For GCN, the original TensorFlow 1 code would not even install. The agent ported it, and matched all three datasets.",
  },
  {
    id: "knowledge",
    text: "Each team also gets a knowledge base. Papers are linked by shared authors, shared keywords, and similar content, with search over everything the team has saved.",
  },
  {
    id: "scoreboard",
    text: `We used a batch of quick papers as a test bed for the agent. So far, ${papers} papers have gone through the pipeline, and ${reproduced} of ${experiments} experiments reproduced. Most failures pointed to a bug in Paperstein itself, and we fixed each one.`,
  },
  {
    id: "kiro",
    text: "Kiro built Paperstein. Specs in EARS form came first, then the tasks. Steering files set the stack and the rules. A hook blocks admin merges. Sub-agents built independent changes in parallel.",
  },
  {
    id: "engine",
    text: "And Kiro runs Paperstein. For every project, the backend launches the Kiro command line in headless mode, with a custom agent that talks to Paperstein through an MCP server. The agent never touches the database; it reports everything through those tools.",
  },
  {
    id: "advantages",
    text: `The result: over ${prFloor} small pull requests, none merged on a failing build, with one hundred percent line coverage on both sides.`,
  },
  {
    id: "outro",
    text: "That's Paperstein. It's alive!",
  },
] as const;
