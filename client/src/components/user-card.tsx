import { useState } from "react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { UserPlusIcon, MapPinIcon, BriefcaseIcon } from "lucide-react";
import { cn } from "@/lib/utils";

interface UserCardProps {
  id: number;
  name: string;
  location: string;
  tripsCount: number;
  profileImage: string;
  topDestinations: string[];
  className?: string;
}

export function UserCard({
  id,
  name,
  location,
  tripsCount,
  profileImage,
  topDestinations,
  className
}: UserCardProps) {
  const [following, setFollowing] = useState(false);

  // Array of colors for the destination tags
  const tagColors = [
    "bg-blue-100 text-blue-800",
    "bg-green-100 text-green-800",
    "bg-yellow-100 text-yellow-800",
    "bg-pink-100 text-pink-800",
    "bg-purple-100 text-purple-800"
  ];

  return (
    <Card className={cn("overflow-hidden animate-fade-in", className)}>
      <div className="flex items-center p-6">
        <img 
          className="h-16 w-16 rounded-full object-cover" 
          src={profileImage} 
          alt={`${name}'s profile`} 
        />
        <div className="ml-4">
          <h3 className="text-lg font-medium text-gray-900">{name}</h3>
          <div className="flex items-center text-sm text-gray-500">
            <MapPinIcon className="h-4 w-4 mr-1" />
            <span>{location}</span>
          </div>
          <div className="flex items-center mt-1 text-sm text-gray-500">
            <BriefcaseIcon className="h-4 w-4 mr-1" />
            <span>{tripsCount} trips shared</span>
          </div>
        </div>
      </div>
      <div className="border-t border-gray-200 bg-gray-50 px-6 py-4">
        <div className="text-sm">
          <p className="font-medium text-gray-700">Top Destinations:</p>
          <div className="mt-1 flex flex-wrap gap-2">
            {topDestinations.map((destination, index) => (
              <span 
                key={destination}
                className={cn(
                  "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium",
                  tagColors[index % tagColors.length]
                )}
              >
                {destination}
              </span>
            ))}
          </div>
        </div>
        <div className="mt-4">
          <Button
            variant={following ? "outline" : "default"}
            className="w-full"
            onClick={() => setFollowing(!following)}
          >
            <UserPlusIcon className="h-4 w-4 mr-2" />
            {following ? "Following" : "Follow"}
          </Button>
        </div>
      </div>
    </Card>
  );
}
