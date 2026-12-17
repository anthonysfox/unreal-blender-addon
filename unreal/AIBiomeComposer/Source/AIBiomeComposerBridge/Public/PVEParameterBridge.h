#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "PVEParameterBridge.generated.h"

class UPCGGraph;

/**
 * Optional Editor-only Python/Blueprint bridge for mutating FInstancedPropertyBag
 * user_parameters on UPCGGraph / ProceduralVegetationGraph assets in UE 5.9.
 *
 * Kept opt-in (not registered under AIBiomeComposer.uplugin "Modules" by default)
 * so Python-only installs launch cleanly without requiring Visual Studio compilation.
 */
UCLASS()
class AIBIOMECOMPOSERBRIDGE_API UPVEParameterBridge : public UBlueprintFunctionLibrary
{
    GENERATED_BODY()

public:
    UFUNCTION(BlueprintCallable, Category = "AI Biome Composer|PVE")
    static bool SetGraphScalarParam(UPCGGraph* Graph, FName ParamName, float Value);

    UFUNCTION(BlueprintCallable, Category = "AI Biome Composer|PVE")
    static bool SetGraphIntParam(UPCGGraph* Graph, FName ParamName, int32 Value);

    UFUNCTION(BlueprintCallable, Category = "AI Biome Composer|PVE")
    static bool SetGraphBoolParam(UPCGGraph* Graph, FName ParamName, bool Value);

    /**
     * Sets a generic UObject / FSoftObjectPath user_parameter (supports UMaterialInterface,
     * UDataAsset, Megaplants foliage palettes, or any UObject asset path).
     */
    UFUNCTION(BlueprintCallable, Category = "AI Biome Composer|PVE")
    static bool SetGraphSoftObjectParam(UPCGGraph* Graph, FName ParamName, const FString& AssetObjectPath);
};
