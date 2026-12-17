#include "PVEParameterBridge.h"

#include "Modules/ModuleManager.h"
#include "PCGGraph.h"
#include "StructUtils/PropertyBag.h"
#include "UObject/SoftObjectPath.h"

IMPLEMENT_MODULE(FDefaultModuleImpl, AIBiomeComposerBridge)

bool UPVEParameterBridge::SetGraphScalarParam(UPCGGraph* Graph, FName ParamName, float Value)
{
    if (!Graph || ParamName.IsNone())
    {
        return false;
    }
    FInstancedPropertyBag* Bag = const_cast<FInstancedPropertyBag*>(Graph->GetUserParametersStruct());
    if (!Bag || !Bag->IsValid())
    {
        return false;
    }
    const EPropertyBagResult Res = Bag->SetValueFloat(ParamName, Value);
    if (Res == EPropertyBagResult::Success)
    {
        Graph->Modify();
        return true;
    }
    const EPropertyBagResult DoubleRes = Bag->SetValueDouble(ParamName, static_cast<double>(Value));
    if (DoubleRes == EPropertyBagResult::Success)
    {
        Graph->Modify();
        return true;
    }
    return false;
}

bool UPVEParameterBridge::SetGraphIntParam(UPCGGraph* Graph, FName ParamName, int32 Value)
{
    if (!Graph || ParamName.IsNone())
    {
        return false;
    }
    FInstancedPropertyBag* Bag = const_cast<FInstancedPropertyBag*>(Graph->GetUserParametersStruct());
    if (!Bag || !Bag->IsValid())
    {
        return false;
    }
    if (Bag->SetValueInt32(ParamName, Value) == EPropertyBagResult::Success)
    {
        Graph->Modify();
        return true;
    }
    return false;
}

bool UPVEParameterBridge::SetGraphBoolParam(UPCGGraph* Graph, FName ParamName, bool Value)
{
    if (!Graph || ParamName.IsNone())
    {
        return false;
    }
    FInstancedPropertyBag* Bag = const_cast<FInstancedPropertyBag*>(Graph->GetUserParametersStruct());
    if (!Bag || !Bag->IsValid())
    {
        return false;
    }
    if (Bag->SetValueBool(ParamName, Value) == EPropertyBagResult::Success)
    {
        Graph->Modify();
        return true;
    }
    return false;
}

bool UPVEParameterBridge::SetGraphSoftObjectParam(UPCGGraph* Graph, FName ParamName, const FString& AssetObjectPath)
{
    if (!Graph || ParamName.IsNone() || AssetObjectPath.IsEmpty())
    {
        return false;
    }
    FInstancedPropertyBag* Bag = const_cast<FInstancedPropertyBag*>(Graph->GetUserParametersStruct());
    if (!Bag || !Bag->IsValid())
    {
        return false;
    }
    const FSoftObjectPath SoftPath(AssetObjectPath);
    if (Bag->SetValueSoftPath(ParamName, SoftPath) == EPropertyBagResult::Success)
    {
        Graph->Modify();
        return true;
    }
    if (UObject* LoadedObj = SoftPath.TryLoad())
    {
        if (Bag->SetValueObject(ParamName, LoadedObj) == EPropertyBagResult::Success)
        {
            Graph->Modify();
            return true;
        }
    }
    return false;
}
