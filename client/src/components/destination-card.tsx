import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Image } from "@/components/ui/image";
import { cn } from "@/lib/utils";

interface DestinationCardProps {
  id: number;
  name: string;
  country: string;
  imageUrl: string;
  itineraryCount: number;
  className?: string;
}

export function DestinationCard({
  id,
  name,
  country,
  imageUrl,
  itineraryCount,
  className
}: DestinationCardProps) {
  return (
    <Card className={cn("overflow-hidden hover:shadow-lg transition-all transform hover:-translate-y-1", className)}>
      <Image
        src={imageUrl}
        alt={`${name}, ${country}`}
        className="h-32 w-full"
      />
      <CardContent className="p-4">
        <h4 className="text-lg font-medium text-gray-900">{name}, {country}</h4>
        <p className="text-sm text-gray-500">{itineraryCount} itineraries</p>
        <Button 
          variant="outline" 
          className="mt-3 w-full"
        >
          View Destination
        </Button>
      </CardContent>
    </Card>
  );
}
