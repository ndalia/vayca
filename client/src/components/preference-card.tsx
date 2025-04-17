import { useState } from "react";
import { Card, CardContent } from "@/components/ui/card";
import { Image } from "@/components/ui/image";
import { Check } from "lucide-react";
import { cn } from "@/lib/utils";

interface PreferenceCardProps {
  id: string;
  name: string;
  imageUrl: string;
  className?: string;
  selected?: boolean;
  onToggle?: (id: string, selected: boolean) => void;
}

export function PreferenceCard({
  id,
  name,
  imageUrl,
  className,
  selected = false,
  onToggle
}: PreferenceCardProps) {
  const [isSelected, setIsSelected] = useState(selected);

  const handleClick = () => {
    const newSelected = !isSelected;
    setIsSelected(newSelected);
    if (onToggle) {
      onToggle(id, newSelected);
    }
  };

  return (
    <Card 
      className={cn(
        "text-center cursor-pointer hover:shadow-md transition-all transform hover:-translate-y-1",
        isSelected && "ring-2 ring-primary ring-offset-2",
        className
      )}
      onClick={handleClick}
    >
      <CardContent className="p-4 flex flex-col items-center">
        <div className="relative">
          <Image
            src={imageUrl}
            alt={name}
            aspectRatio="square"
            className="w-full h-32 rounded-md"
          />
          {isSelected && (
            <div className="absolute -top-2 -right-2 bg-primary text-white rounded-full p-1">
              <Check className="h-4 w-4" />
            </div>
          )}
        </div>
        <h3 className="mt-4 text-gray-900 text-sm font-medium">{name}</h3>
      </CardContent>
    </Card>
  );
}
