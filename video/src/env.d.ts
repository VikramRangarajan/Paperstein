declare module "*?scene" {
  import type { FullSceneDescription, ThreadGeneratorFactory } from "@revideo/core";
  import type { View2D } from "@revideo/2d";
  const description: FullSceneDescription<ThreadGeneratorFactory<View2D>>;
  export default description;
}
