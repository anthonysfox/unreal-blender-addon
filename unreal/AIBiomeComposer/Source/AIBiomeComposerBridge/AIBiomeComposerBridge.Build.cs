using UnrealBuildTool;

public class AIBiomeComposerBridge : ModuleRules
{
    public AIBiomeComposerBridge(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = ModuleRules.PCHUsageMode.UseExplicitOrSharedPCHs;

        PublicDependencyModuleNames.AddRange(new string[]
        {
            "Core",
            "CoreUObject",
            "Engine",
            "PCG",
            "StructUtils"
        });
    }
}
