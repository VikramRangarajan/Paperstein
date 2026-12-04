import { makeProject } from "@revideo/core";
import advantages from "./scenes/advantages?scene";
import engine from "./scenes/engine?scene";
import intro from "./scenes/intro?scene";
import kiro from "./scenes/kiro?scene";
import outro from "./scenes/outro?scene";
import pipeline from "./scenes/pipeline?scene";
import problem from "./scenes/problem?scene";
import result from "./scenes/result?scene";

export default makeProject({
  scenes: [intro, problem, pipeline, result, kiro, engine, advantages, outro],
  settings: { shared: { size: { x: 1920, y: 1080 } } },
});
