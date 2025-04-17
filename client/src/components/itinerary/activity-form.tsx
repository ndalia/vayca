import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { 
  DragHandleDots2Icon, 
  TrashIcon 
} from "@radix-ui/react-icons";

interface Activity {
  title: string;
  time: string;
  description: string;
  order: number;
}

interface ActivityFormProps {
  activity: Activity;
  onChange: (updatedActivity: Activity) => void;
  onRemove: () => void;
}

export function ActivityForm({ activity, onChange, onRemove }: ActivityFormProps) {
  const handleChange = (field: keyof Activity, value: string) => {
    onChange({
      ...activity,
      [field]: value
    });
  };

  return (
    <div className="bg-gray-50 rounded-md p-3">
      <div className="flex items-center justify-between">
        <Select
          value={activity.time}
          onValueChange={(value) => handleChange("time", value)}
        >
          <SelectTrigger className="w-[120px]">
            <SelectValue placeholder="Time" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="Morning">Morning</SelectItem>
            <SelectItem value="Afternoon">Afternoon</SelectItem>
            <SelectItem value="Evening">Evening</SelectItem>
            <SelectItem value="All Day">All Day</SelectItem>
          </SelectContent>
        </Select>
        <div className="flex space-x-2">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="text-gray-400 hover:text-gray-500"
          >
            <DragHandleDots2Icon className="h-4 w-4" />
          </Button>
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
      
      <div className="mt-2">
        <Input
          value={activity.title}
          onChange={(e) => handleChange("title", e.target.value)}
          placeholder="Activity name"
        />
      </div>
      
      <div className="mt-2">
        <Textarea
          value={activity.description}
          onChange={(e) => handleChange("description", e.target.value)}
          placeholder="Activity details..."
          rows={2}
          className="resize-none"
        />
      </div>
    </div>
  );
}
