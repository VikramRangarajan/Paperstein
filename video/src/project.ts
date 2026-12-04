import { makeProject } from "@revideo/core";
import advantages from "./scenes/advantages?scene";
import demo from "./scenes/demo?scene";
import engine from "./scenes/engine?scene";
import intro from "./scenes/intro?scene";
import kiro from "./scenes/kiro?scene";
import knowledge from "./scenes/knowledge?scene";
import outro from "./scenes/outro?scene";
import pipeline from "./scenes/pipeline?scene";
import problem from "./scenes/problem?scene";
import scoreboard from "./scenes/scoreboard?scene";

export default makeProject({
  scenes: [intro, problem, pipeline, demo, knowledge, scoreboard, kiro, engine, advantages, outro],
  settings: { shared: { size: { x: 1920, y: 1080 } } },
});
