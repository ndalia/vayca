import { useState } from "react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { 
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger
} from "@/components/ui/accordion";
import { 
  DragHandleDots2Icon, 
  TrashIcon, 
  PlusCircledIcon 
} from "@radix-ui/react-icons";
import { ActivityForm } from "./activity-form";
import type { DayFormData } from "./itinerary-form";

interface DayFormProps {
  day: DayFormData;
  onChange: (day: DayFormData) => void;
  onRemove: () => void;
}

export function DayForm({ day, onChange, onRemove }: DayFormProps) {
  const [accordionValue, setAccordionValue] = useState<string>("day-content");

  const handleTitleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onChange({
      ...day,
      title: e.target.value
    });
  };

  const addActivity = () => {
    const newActivities = [
      ...day.activities,
      {
        title: "",
        time: day.activities.length === 0 ? "Morning" : 
              day.activities.length === 1 ? "Afternoon" : "Evening",
        description: "",
        order: day.activities.length + 1
      }
    ];
    
    onChange({
      ...day,
      activities: newActivities
    });
  };

  const updateActivity = (index: number, updatedActivity: any) => {
    const newActivities = [...day.activities];
    newActivities[index] = updatedActivity;
    
    onChange({
      ...day,
      activities: newActivities
    });
  };

  const removeActivity = (index: number) => {
    if (day.activities.length === 1) {
      // Keep at least one activity
      const resetActivity = {
        title: "",
        time: "Morning",
        description: "",
        order: 1
      };
      
      onChange({
        ...day,
        activities: [resetActivity]
      });
      return;
    }
    
    // Remove the activity and reorder the remaining ones
    const newActivities = day.activities
      .filter((_, i) => i !== index)
      .map((activity, i) => ({
        ...activity,
        order: i + 1
      }));
    
    onChange({
      ...day,
      activities: newActivities
    });
  };

  return (
    <div className="mt-4 border border-gray-200 rounded-md">
      <div className="border-b border-gray-200 bg-gray-50 px-4 py-4 sm:px-6">
        <div className="flex items-center justify-between">
          <h5 className="text-sm font-medium text-gray-900">Day {day.dayNumber}</h5>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            onClick={onRemove}
            className="text-gray-400 hover:text-red-500"
          >
            <TrashIcon className="h-4 w-4" />
          </Button>
        </div>
      </div>
      
      <Accordion
        type="single"
        collapsible
        value={accordionValue}
        onValueChange={setAccordionValue}
        className="w-full"
      >
        <AccordionItem value="day-content" className="border-0">
          <AccordionTrigger className="px-4 py-2 hover:no-underline">
            <span className="text-sm font-medium">Day Details</span>
          </AccordionTrigger>
          <AccordionContent className="px-4 pb-4">
            <div className="space-y-4">
              <div>
                <label htmlFor={`day-title-${day.dayNumber}`} className="block text-sm font-medium text-gray-700">
                  Day Title
                </label>
                <div className="mt-1">
                  <Input
                    id={`day-title-${day.dayNumber}`}
                    value={day.title}
                    onChange={handleTitleChange}
                    placeholder="Arrival & Exploration..."
                  />
                </div>
              </div>
              
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <h6 className="text-sm font-medium text-gray-700">Activities</h6>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={addActivity}
                    className="text-primary hover:bg-primary-50 p-1"
                  >
                    <PlusCircledIcon className="h-4 w-4" />
                  </Button>
                </div>
                
                {day.activities.map((activity, index) => (
                  <ActivityForm
                    key={index}
                    activity={activity}
                    onChange={(updatedActivity) => updateActivity(index, updatedActivity)}
                    onRemove={() => removeActivity(index)}
                  />
                ))}
              </div>
            </div>
          </AccordionContent>
        </AccordionItem>
      </Accordion>
    </div>
  );
}
